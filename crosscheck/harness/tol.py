"""Honest per-operation tolerances.

A correct implementation can never exceed the deterministic bound; it rarely
exceeds the probabilistic one. We flag a FAULT only above the deterministic
bound (so false alarms on correct code are impossible by construction, up to
the reference's own fp64 error ~1e-16), and SUSPECT above the probabilistic one.

Dot product of length K in a format with unit roundoff u
(Higham, Accuracy and Stability, Thm 3.5; Higham & Mary 2019):
    |fl(x.y) - x.y| <= gamma_K * |x|.|y|,  gamma_K = K u / (1 - K u)
    w.h.p. (1 - 2 exp(-lam^2 (1-u)^2 / 2)):  <= lam sqrt(K) u |x|.|y| (approx)
"""
import numpy as np

U = {"fp32": 2.0**-24, "fp16": 2.0**-11, "bf16": 2.0**-8, "fp64": 2.0**-53}

def gamma(k, u):
    ku = k * u
    return np.inf if ku >= 1 else ku / (1 - ku)

def dot_bounds(absprod, K, u, lam=6.0):
    """absprod = |A| @ |B| computed in fp64. Returns (deterministic, probabilistic)."""
    return gamma(K, u) * absprod, lam * np.sqrt(K) * u * absprod

def classify(err, det, prob, floor=0.0):
    """Return 'fault' if any element exceeds the hard bound, else 'suspect'/'ok'."""
    det = det + floor; prob = prob + floor
    if np.any(err > det): return "fault", float(np.max(err / np.maximum(det, 1e-300)))
    if np.any(err > prob): return "suspect", float(np.max(err / np.maximum(prob, 1e-300)))
    return "ok", float(np.max(err / np.maximum(prob, 1e-300))) if err.size else 0.0
