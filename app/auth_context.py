from contextvars import ContextVar, Token

_forwarded_auth_token: ContextVar[str | None] = ContextVar(
    "forwarded_auth_token", default=None
)


def set_forwarded_auth_token(raw_token: str | None) -> Token[str | None]:
    token = raw_token.strip() if raw_token is not None else None
    if token and token.lower().startswith("bearer "):
        token = token[7:].strip()
    return _forwarded_auth_token.set(token)


def get_forwarded_auth_token() -> str | None:
    return _forwarded_auth_token.get()


def reset_forwarded_auth_token(reset_token: Token[str | None]) -> None:
    _forwarded_auth_token.reset(reset_token)
