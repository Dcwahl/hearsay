"""Engine A: resident wav2vec2 CTC phone scorer.

  * logprobs()   one forward pass -> (T, V) log posteriors, 20 ms frames
  * collapse()   Mandarin: merge each final's pitch-digit variants into one class
  * recognize()  greedy CTC decode ("what raw IPA the model heard")
  * viterbi()    CTC forced alignment -> [start, end] frame per expected phone
  * gop()        substitution goodness-of-pronunciation per expected phone, batched
                 into a few F.ctc_loss calls (the same maths as
                 ../lang-learning-experiments/analysis/score.py)
  * seq_ll()     total CTC log-likelihood of a phone sequence (minimal pairs)

The forward pass runs on Apple-GPU (MPS) when available: ~65 ms for a 3 s take with
logits identical to CPU (max |diff| ~1e-3), and - unlike CPU weights - the Metal buffers
aren't compressed/swapped by macOS when the server sits idle, so there are no multi-second
"first take after a pause" stalls. PL_DEVICE=cpu forces CPU. CTC (alignment, GOP,
likelihoods) always runs on CPU: MPS does not implement ctc_loss for every shape, and
for L < 50 the CPU version takes a few ms.
"""

from __future__ import annotations

import os
import threading

import numpy as np
import torch
import torch.nn.functional as F

from .vocab_map import MODEL_NAME, VocabMap

FRAME_MS = 20
_JUNK = {"??", "S", "X", "N", "dZ", "tS", 'u"', "s^", "t^", "d^", "ɪ^", "t^ː", "1", "ʲ", "t[", "d["}


class Scorer:
    def __init__(self, device: str | None = None, threads: int | None = None):
        from transformers import AutoModelForCTC, AutoProcessor
        from transformers.utils import logging as hf_logging

        # no "Loading weights" bar: it clutters the server log and its tqdm lock is a
        # multiprocessing semaphore that outlives a fast exit ("leaked semaphore" warning)
        hf_logging.disable_progress_bar()
        torch.set_num_threads(threads or int(os.environ.get("PL_THREADS", min(8, os.cpu_count() or 4))))
        self.device = device or os.environ.get("PL_DEVICE") or ("mps" if torch.backends.mps.is_available() else "cpu")
        self.proc = AutoProcessor.from_pretrained(MODEL_NAME)
        self.model = AutoModelForCTC.from_pretrained(MODEL_NAME).eval().to(self.device)
        tok = self.proc.tokenizer
        self.vocab: dict[str, int] = tok.get_vocab()
        self.id2tok = {i: t for t, i in self.vocab.items()}
        self.blank = tok.pad_token_id
        self.V = len(self.vocab)
        special = set(tok.all_special_ids)
        self.vmap = VocabMap(self.vocab)
        fam = self.vmap.fam

        # Mandarin collapse: every family member's mass is summed into the representative.
        self.fam_groups = []
        nonrep = set()
        for b, ms in fam.members.items():
            rep = self.vocab[fam.rep(b)]
            ids = [self.vocab[m] for m in ms]
            self.fam_groups.append((rep, ids))
            nonrep |= {i for i in ids if i != rep}
        self.fam_rep_ids = {rep for rep, _ in self.fam_groups}
        clean = [i for i in sorted(self.id2tok) if i not in special and self.id2tok[i] not in _JUNK]
        # pt-br pool: plain IPA (no Mandarin pitch-digit tokens)
        self.pool_plain = [i for i in clean if fam.base_of.get(self.id2tok[i], self.id2tok[i]) == self.id2tok[i]]
        # cmn pool: one token per tone family + all plain IPA
        self.pool_cmn = sorted(set(self.pool_plain) | self.fam_rep_ids)
        self.nonrep_mask = torch.zeros(self.V, dtype=torch.bool)
        self.nonrep_mask[list(nonrep)] = True
        self.lock = threading.Lock()

    # ------------------------------------------------------------------ model
    @torch.no_grad()
    def logprobs(self, audio: np.ndarray) -> torch.Tensor:
        inputs = self.proc(audio, sampling_rate=16000, return_tensors="pt")
        with self.lock:
            try:
                logits = self.model(inputs.input_values.to(self.device)).logits[0]
            except RuntimeError:
                if self.device == "cpu":
                    raise
                print(f"[acoustic] forward on {self.device} failed; falling back to CPU", flush=True)
                self.device = "cpu"
                self.model = self.model.to("cpu")
                logits = self.model(inputs.input_values).logits[0]
        return logits.float().cpu().log_softmax(-1)

    def collapse(self, logp: torch.Tensor) -> torch.Tensor:
        """Tone-agnostic log posteriors: family rep column = logsumexp(family columns),
        other family members masked out."""
        out = logp.clone()
        for rep, ids in self.fam_groups:
            out[:, rep] = torch.logsumexp(logp[:, ids], dim=-1)
        out[:, self.nonrep_mask] = -1e4
        return out

    def tok_name(self, i: int, strip_tone: bool = False) -> str:
        t = self.id2tok[i]
        if strip_tone:
            b = self.vmap.fam.base_of.get(t)
            if b is not None:
                return b
        return t

    def recognize(self, logp: torch.Tensor, strip_tone: bool = False) -> list[dict]:
        ids = logp.argmax(-1).tolist()
        out, prev = [], None
        for f, i in enumerate(ids):
            if i != prev and i != self.blank:
                out.append({"tok": self.tok_name(i, strip_tone), "frame": f})
            prev = i
        return out

    # -------------------------------------------------------------- alignment
    def viterbi(self, logp: torch.Tensor, target: list[int]) -> tuple[list[tuple[int, int]], float]:
        """CTC forced alignment. Returns ([(first_frame, last_frame)] per target token,
        path log-prob). Falls back to an even split if the audio is too short."""
        lp = logp.numpy()
        T, L = lp.shape[0], len(target)
        ext = np.full(2 * L + 1, self.blank, dtype=np.int64)
        ext[1::2] = target
        S = len(ext)
        emit = lp[:, ext]  # (T, S)
        NEG = -1e30
        allow2 = np.zeros(S, dtype=bool)
        allow2[3::2] = ext[3::2] != ext[1:-2:2]  # skip blank between different tokens
        dp = np.full(S, NEG)
        dp[0] = emit[0, 0]
        if S > 1:
            dp[1] = emit[0, 1]
        bp = np.zeros((T, S), dtype=np.int8)
        for t in range(1, T):
            s0 = dp
            s1 = np.concatenate(([NEG], dp[:-1]))
            s2 = np.where(allow2, np.concatenate(([NEG, NEG], dp[:-2])), NEG)
            stack = np.stack([s0, s1, s2])
            k = stack.argmax(0)
            dp = stack[k, np.arange(S)] + emit[t]
            bp[t] = k
        ends = [S - 1, S - 2] if S > 1 else [0]
        s = max(ends, key=lambda e: dp[e])
        score = float(dp[s])
        if score < -1e29:
            step = T / max(1, L)
            return [(int(i * step), max(int(i * step), int((i + 1) * step) - 1)) for i in range(L)], float("-inf")
        path = np.empty(T, dtype=np.int64)
        for t in range(T - 1, -1, -1):
            path[t] = s
            s -= bp[t, s]
        spans = []
        for k in range(L):
            fr = np.flatnonzero(path == 2 * k + 1)
            spans.append((int(fr[0]), int(fr[-1])) if len(fr) else (-1, -1))
        # tokens never visited can't happen in a valid path, but keep spans monotone anyway
        for k in range(L):
            if spans[k][0] < 0:
                prev_end = spans[k - 1][1] if k else 0
                spans[k] = (prev_end, prev_end)
        return spans, score

    # ------------------------------------------------------------ likelihoods
    def batch_ll(self, logp: torch.Tensor, rows: list[list[int]], chunk: int = 384) -> np.ndarray:
        """-CTC loss (sum log-likelihood) of each row against the same logp."""
        if not rows:
            return np.zeros(0)
        cols = sorted({self.blank} | {t for r in rows for t in r})
        remap = {c: j for j, c in enumerate(cols)}
        lp = logp[:, cols].contiguous()
        T, C = lp.shape
        Lmax = max(1, max(len(r) for r in rows))
        out = np.empty(len(rows))
        for a in range(0, len(rows), chunk):
            part = rows[a : a + chunk]
            n = len(part)
            tgt = torch.zeros((n, Lmax), dtype=torch.long)
            lens = torch.tensor([len(r) for r in part], dtype=torch.long)
            for k, r in enumerate(part):
                if r:
                    tgt[k, : len(r)] = torch.tensor([remap[t] for t in r])
            x = lp[:, None, :].expand(T, n, C)
            ll = -F.ctc_loss(x, tgt, torch.full((n,), T, dtype=torch.long), lens,
                             blank=remap[self.blank], reduction="none", zero_infinity=False)
            out[a : a + n] = ll.numpy()
        return out

    def seq_ll(self, logp: torch.Tensor, target: list[int]) -> float:
        return float(self.batch_ll(logp, [target])[0])

    def gop(self, logp, target, spans, ok, pool, topk=16, extra=None, expand=None):
        """Substitution GOP per expected token.

        For phone i we compare the best *acceptable* reading of the utterance (the
        expected sequence, or i swapped for an accepted variant) against the best
        *unacceptable* one (i swapped for any other candidate, or deleted):
            gop_i = good_ll - max(good_ll, best_bad_ll)      (<= 0)
        Candidates for i = top-k tokens by posterior near i's aligned frames, plus
        `extra(i)` (known confusions / variants). Tokens with no posterior mass near
        i cannot win, so pruning doesn't change the answer, only the cost.
        `expand(i)` gives accepted multi-token readings of i (list of id lists).
        """
        T = logp.shape[0]
        L = len(target)
        base = self.seq_ll(logp, target)
        pool_t = torch.tensor(pool)
        rows, owners, names = [], [], []
        for i in range(L):
            s, e = spans[i]
            lo, hi = max(0, s - 3), min(T, e + 4)
            win = logp[lo:hi, pool_t].max(0).values
            k = min(topk, len(pool))
            top = pool_t[win.topk(k).indices].tolist()
            cands = set(top) | set(extra(i) if extra else ())
            cands.discard(target[i])
            cands.discard(self.blank)
            for c in sorted(cands):
                r = list(target)
                r[i] = c
                rows.append(r)
                owners.append(i)
                names.append(c)
            if L > 1:
                rows.append(target[:i] + target[i + 1 :])
                owners.append(i)
                names.append(None)
            for seq in (expand(i) if expand else ()):
                rows.append(target[:i] + list(seq) + target[i + 1 :])
                owners.append(i)
                names.append(("expand", tuple(seq)))
        ll = self.batch_ll(logp, rows)
        res = []
        owners = np.array(owners)
        for i in range(L):
            idx = np.flatnonzero(owners == i)
            good, good_alt, bad, bad_alt = base, None, -np.inf, None
            strict, strict_alt = -np.inf, None
            for j in idx:
                alt = names[j]
                v = ll[j]
                if v > strict and not isinstance(alt, tuple):
                    strict, strict_alt = v, alt
                if isinstance(alt, tuple) or ok(i, alt):
                    if v > good:
                        good, good_alt = v, alt
                elif v > bad:
                    bad, bad_alt = v, alt
            res.append({
                "gop": round(float(good - max(good, bad)), 3),
                "best_alt": bad_alt,
                "gop_strict": round(float(base - max(base, strict)), 3),
                "best_alt_strict": strict_alt,
                # an accepted variant explained the audio better than the textbook phone
                "variant": list(good_alt[1]) if isinstance(good_alt, tuple) else good_alt,
                "margin": round(float(good - bad), 3) if np.isfinite(bad) else None,
            })
        return res, base
