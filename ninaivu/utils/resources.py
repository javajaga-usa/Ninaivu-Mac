"""The resource budget Ninaivu starts with: everything at its best.

The Spectrum edition runs on one machine — a Mac Studio — and there are no
resource modes to choose. Every start asks this computer how many logical
cores it has and takes every one of them for the background work: the scan's
workers and the analysis threads get *count* each, the web server gets twice
that many (between 8 and 32), and the numerical libraries are told the same.

The server's own plan (server/tuning.py) is what the running server honours;
this is the answer to the parts that ask before the plan is in.
"""
import os

#: What the server decided for this machine (server/tuning.py), once the
#: server has started; the budget's numbers until then.
_TUNED = {}


def tune(**values):
    """Remember the tuned numbers the parts below ask for."""
    _TUNED.update({k: int(v) for k, v in values.items() if v})


def compute_threads():
    """Threads the image model, ffmpeg and the editing models may use."""
    return max(1, int(_TUNED.get('compute_threads') or budget()['compute_threads']))


#: The most a helper pool (face reads, video moments, audio pictures, text
#: readers, the image model's decoding) is given, however large the machine.
#: It was eight: a twenty-core machine in Peak was planned twenty workers and
#: read text on eight readers of two threads each, sixteen of its cores. The
#: pools are half the workers, and the workers are already held to the
#: machine's memory by the tuning, so the cap only stops a sixty-four-core
#: server opening thirty-two videos at once.
MAX_HELPERS = 16


def helpers(workers, cap=MAX_HELPERS):
    """Threads for a pass's helper pool, from the scan workers the tuning
    chose: as many as the workers up to four, as before, and half of them
    beyond that, up to *cap*. Four was the limit whatever the machine, so an
    eighteen-core machine read four videos at a time with fourteen cores idle."""
    try:
        workers = int(workers or 1)
    except (TypeError, ValueError):
        workers = 1
    return max(1, min(cap, max(min(4, workers), workers // 2)))


def budget(cpus=None):
    """Everything at its best: every logical core to the scan's workers and
    the analysis threads, twice that many (8–32) to the web server."""
    count = max(1, cpus or os.cpu_count() or 4)
    workers, compute = count, count
    requests = max(8, min(32, count * 2))
    return {'workers': workers, 'compute_threads': compute, 'server_threads': requests,
            'model_keep_alive': 0}


def environment():
    """The environment the server should start with: the numerical libraries
    told how many threads they may use."""
    values = budget()
    return {'NINAIVU_WORKERS': str(values['workers']),
            'NINAIVU_SERVER_THREADS': str(values['server_threads']),
            'OMP_NUM_THREADS': str(values['compute_threads']),
            'MKL_NUM_THREADS': str(values['compute_threads']),
            'OPENCV_FOR_THREADS_NUM': str(values['compute_threads']),
            'OPENBLAS_NUM_THREADS': str(values['compute_threads'])}
