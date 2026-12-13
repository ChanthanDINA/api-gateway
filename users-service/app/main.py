from typing import Annotated

from fastapi import APIRouter, Depends, Header

from gateway_common.app import create_app
from gateway_common.security import Principal, current_principal, require_scope

app = create_app("users-service")
api = APIRouter(prefix="/v1")

# Sample data. Replace with this service's own data store.
USERS = [{"id": 1, "username": "demo"}, {"id": 2, "username": "sample"}]


@api.get("/me")
def me(
    principal: Annotated[Principal, Depends(current_principal)],
    x_consumer_username: Annotated[str | None, Header()] = None,
):
    return {
        "username": principal.subject,
        "scopes": sorted(principal.scopes),
        "gateway_consumer": x_consumer_username,
    }


@api.get("", dependencies=[Depends(require_scope("users:read"))])
@api.get("/", dependencies=[Depends(require_scope("users:read"))])
def list_users():
    return {"items": USERS, "count": len(USERS)}


app.include_router(api)
