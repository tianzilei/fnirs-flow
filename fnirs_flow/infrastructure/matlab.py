"""MAT file compatibility for supported SciPy releases."""

from inspect import signature
from typing import Any


def loadmat(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Keep legacy sparse matrices on versions that also support sparse arrays."""
    from scipy.io import loadmat as scipy_loadmat

    if "spmatrix" in signature(scipy_loadmat).parameters:
        kwargs.setdefault("spmatrix", True)
    result: dict[str, Any] = scipy_loadmat(*args, **kwargs)
    return result
