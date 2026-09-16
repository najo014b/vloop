"""
Stimulus-search strategies for the controlled comparison experiment.

Additive package: nothing in verif/core imports it, so the production
engine and CLI are unaffected. See verif/core/strategy.py for the
interface and scripts/run_strategy.py for the runner.

pyswarms / pyvsc are imported lazily inside the PSO and CDG constructors
so the random and ga arms run without the experiment extras installed.
"""

from __future__ import annotations

from typing import Any, Dict

from .encoding import decode, dimensions, encode

__all__ = [
    "STRATEGIES",
    "build",
    "encode",
    "decode",
    "dimensions",
]

def _random(**kwargs: Any):
    from .random_strategy import RandomStrategy

    return RandomStrategy(**kwargs)

def _ga(**kwargs: Any):
    from .ga_strategy import GAStrategy

    return GAStrategy(**kwargs)

def _pso(**kwargs: Any):
    from .pso_strategy import PSOStrategy

    return PSOStrategy(**kwargs)

def _cdg(**kwargs: Any):
    from .cdg_strategy import CDGStrategy

    return CDGStrategy(**kwargs)

#: name -> factory. Keys are the --strategy choices in run_strategy.py.
STRATEGIES: Dict[str, Any] = {
    "random": _random,
    "ga": _ga,
    "pso": _pso,
    "cdg": _cdg,
}

def build(name: str, **kwargs: Any):
    """Construct a strategy by name.

    Raises KeyError with the valid names rather than a bare traceback,
    since this is reached straight from a CLI argument.
    """

    if name not in STRATEGIES:
        raise KeyError(
            f"unknown strategy {name!r}; "
            f"choose from {sorted(STRATEGIES)}"
        )

    return STRATEGIES[name](**kwargs)
