"""Erros que a API traduz em 404 e 409."""


class Conflito(ValueError):
    """Ação que não cabe no estado atual do item (vira 409 na API)."""


class NaoEncontrado(LookupError):
    pass
