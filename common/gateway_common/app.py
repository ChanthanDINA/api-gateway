"""Application factory giving every service the same operational endpoints."""

from collections.abc import Callable

from fastapi import FastAPI, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from gateway_common.observability import ObservabilityMiddleware, configure_logging


def create_app(service: str, is_ready: Callable[[], bool] = lambda: True) -> FastAPI:
    """Create a service app.

    Operational endpoints sit at the root while APIs live under /v1 or
    /partner. Kong only forwards to those prefixes, so metrics and health
    details cannot be reached from outside.
    """
    configure_logging(service)
    app = FastAPI(
        title=service,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        # Automatic redirects would leak the internal hostname in Location.
        redirect_slashes=False,
    )
    app.add_middleware(ObservabilityMiddleware, service=service)

    @app.get("/health/live")
    def live():
        return {"status": "ok", "service": service}

    @app.get("/health")
    def ready():
        if not is_ready():
            raise HTTPException(503, "Service is not ready")
        return {"status": "ok", "service": service}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    return app
