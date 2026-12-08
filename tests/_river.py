"""A straight, narrow reach of the preset's river, for tests that place things across it."""
import numpy as np


def reach(A, m):
    """(j, i, along, across): a channel cell in a narrow straight reach, unit vectors in (row, col) along and across
    the river, and the channel cells along the line across it."""
    ch = m["is_chan"] & m["keep"]; cj = np.argwhere(ch); med = np.median(cj, axis=0)
    best = None
    for j, i in cj[np.argsort(((cj - med) ** 2).sum(1))][:4000:7]:
        nb = cj[((cj - [j, i]) ** 2).sum(1) < 100]
        if len(nb) < 12: continue
        w, v = np.linalg.eigh(np.cov((nb - nb.mean(0)).T))
        if w[-1] < 6 * max(w[0], 1e-6): continue
        d = v[:, -1]; p = np.array([-d[1], d[0]])
        at = lambda s, u: (int(round(j + u[0] * s)), int(round(i + u[1] * s)))
        ok = lambda c: 0 <= c[0] < ch.shape[0] and 0 <= c[1] < ch.shape[1] and ch[c]
        across = [s for s in range(-8, 9) if ok(at(s, p))]
        if not across or max(across) - min(across) > 4 or len(across) != max(across) - min(across) + 1: continue
        if not all(ok(at(s, d)) for s in range(-8, 9)): continue
        best = (int(j), int(i), d, p, across); break
    return best
