from fastapi import APIRouter, Depends

from gateway_common.app import create_app
from gateway_common.security import require_scope

app = create_app("products-service")
api = APIRouter(prefix="/v1", dependencies=[Depends(require_scope("products:read"))])
# Partners hold API keys, not tokens. Kong authenticates and authorizes them;
# this path is only reachable through Kong's key-auth route.
partner = APIRouter(prefix="/partner/v1")

# Sample data. Replace with this service's own data store.
PRODUCTS = [
    {"id": "P-100", "name": "Laptop", "price": 850.00, "currency": "USD"},
    {"id": "P-200", "name": "Monitor", "price": 220.00, "currency": "USD"},
    {"id": "P-300", "name": "Keyboard", "price": 45.00, "currency": "USD"},
]


@api.get("")
@api.get("/")
def list_products():
    return {"items": PRODUCTS, "count": len(PRODUCTS)}


@partner.get("/catalog")
def partner_catalog():
    return {"items": PRODUCTS, "channel": "partner-api"}


app.include_router(api)
app.include_router(partner)
