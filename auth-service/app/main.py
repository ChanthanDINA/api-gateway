import logging
from functools import lru_cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db import session_factory
from app.service import AuthService, RequestInfo, TokenPair
from gateway_common.app import create_app
from gateway_common.observability import request_id_var

log = logging.getLogger("auth")


def database_is_ready() -> bool:
    try:
        with session_factory()() as session:
            session.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError as error:
        log.error("Database is unavailable: %s", type(error).__name__)
        return False


app = create_app("auth-service", is_ready=database_is_ready)


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


api = APIRouter(prefix="/v1", dependencies=[Depends(no_store)])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=256)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105
    expires_in: int


@lru_cache
def get_service() -> AuthService:
    return AuthService(session_factory(), get_settings())


def request_info(x_real_ip: Annotated[str | None, Header()] = None) -> RequestInfo:
    # Kong overwrites X-Real-IP, so clients cannot forge it.
    return RequestInfo(client_ip=x_real_ip and x_real_ip[:64], request_id=request_id_var.get())


Service = Annotated[AuthService, Depends(get_service)]
Info = Annotated[RequestInfo, Depends(request_info)]


def _respond(tokens: TokenPair | None, error: str) -> TokenResponse:
    if tokens is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, error, headers={"WWW-Authenticate": "Bearer"}
        )
    return TokenResponse(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        expires_in=tokens.expires_in,
    )


@api.post("/login")
def login(body: LoginRequest, service: Service, info: Info) -> TokenResponse:
    tokens = service.login(body.username, body.password, info)
    return _respond(tokens, "Invalid username or password")


@api.post("/refresh")
def refresh(body: RefreshRequest, service: Service, info: Info) -> TokenResponse:
    return _respond(service.refresh(body.refresh_token, info), "Invalid refresh token")


@api.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(body: RefreshRequest, service: Service, info: Info) -> None:
    service.logout(body.refresh_token, info)


app.include_router(api)
