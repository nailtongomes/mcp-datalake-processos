"""datalake: esteira de limpeza que aprende."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("datalake")
except PackageNotFoundError:  # pragma: no cover - rodando do fonte sem instalar
    __version__ = "0.0.0"
