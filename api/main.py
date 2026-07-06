"""FastAPI backend for the M11 Lab — vendored M10 backend + M11 instrumentation slots."""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import make_asgi_app

from .observability import (
    MetricsMiddleware,
    RequestIdMiddleware,
    StructuredLoggingMiddleware,
)
from .deps import get_generator, get_nlp, get_session, get_weaviate
from .kg import wrap_kg_query
from .models import (
    ExtractRequest,
    ExtractResponse,
    HealthResponse,
    KGRequest,
    KGResponse,
    RAGRequest,
    RAGResponse,
    UnsupportedQueryDetail,
)
from .nlp import extract_entities
from .rag import compose_rag
from .w9b_mapper.errors import UnsupportedQueryError
from .w9b_mapper.shapes import SUPPORTED_PATTERNS


_logger = logging.getLogger("m11.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.neo4j_driver = None
    app.state.weaviate_client = None
    app.state.nlp = None
    app.state.generator = None
    app.state.degraded = []

    try:
        from neo4j import GraphDatabase
        app.state.neo4j_driver = GraphDatabase.driver(
            os.environ["NEO4J_URI"],
            auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]),
        )
    except Exception as exc:
        app.state.degraded.append(f"neo4j:{exc.__class__.__name__}")

    try:
        import weaviate
        app.state.weaviate_client = weaviate.Client(os.environ["WEAVIATE_URL"])
    except Exception as exc:
        app.state.degraded.append(f"weaviate:{exc.__class__.__name__}")

    try:
        import spacy
        app.state.nlp = spacy.load("en_core_web_sm")
    except Exception as exc:
        app.state.degraded.append(f"spacy:{exc.__class__.__name__}")

    try:
        from .m8_rag import load_generator
        app.state.generator = load_generator()
    except Exception as exc:
        app.state.degraded.append(f"generator:{exc.__class__.__name__}")

    if app.state.degraded:
        _logger.warning(
            "M11 backend started in DEGRADED mode (missing: %s). "
            "Live stack (docker compose up -d) is required for full behavior.",
            ", ".join(app.state.degraded),
        )

    yield

    if app.state.neo4j_driver is not None:
        try:
            app.state.neo4j_driver.close()
        except Exception:
            pass


app = FastAPI(title="M11 Backend", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.environ.get("WEB_ORIGIN", "http://localhost:3000")],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Metrics innermost, logging middle, request-id outermost
app.add_middleware(MetricsMiddleware)
app.add_middleware(StructuredLoggingMiddleware)
app.add_middleware(RequestIdMiddleware)

# Mount /metrics
app.mount("/metrics", make_asgi_app())


# ---------------------------------------------------------------------------
# Vendored M10 endpoints (do not modify).
# ---------------------------------------------------------------------------

@app.get("/healthz", response_model=HealthResponse)
def healthz() -> HealthResponse:
    return HealthResponse(status="ok")


@app.get("/readyz")
def readyz():
    detail = {"neo4j": "unknown", "weaviate": "unknown"}
    driver = getattr(app.state, "neo4j_driver", None)
    weaviate_client = getattr(app.state, "weaviate_client", None)

    if driver is None:
        detail["neo4j"] = "not-configured"
    else:
        try:
            with driver.session() as session:
                session.run("RETURN 1").single()
            detail["neo4j"] = "ok"
        except Exception as exc:
            detail["neo4j"] = f"unavailable: {exc.__class__.__name__}"

    if weaviate_client is None:
        detail["weaviate"] = "not-configured"
    else:
        try:
            if weaviate_client.is_ready():
                detail["weaviate"] = "ok"
            else:
                detail["weaviate"] = "not ready"
        except Exception as exc:
            detail["weaviate"] = f"unavailable: {exc.__class__.__name__}"

    if detail["neo4j"] != "ok" or detail["weaviate"] != "ok":
        raise HTTPException(status_code=503, detail=detail)
    return detail


@app.post("/extract", response_model=ExtractResponse)
def extract(req: ExtractRequest) -> ExtractResponse:
    nlp = getattr(app.state, "nlp", None)
    if nlp is None:
        return ExtractResponse(entities=[])
    return ExtractResponse(entities=extract_entities(req.text, nlp))


@app.post("/kg/query", response_model=KGResponse)
def kg_query(req: KGRequest) -> KGResponse:
    driver = getattr(app.state, "neo4j_driver", None)
    if driver is None:
        return KGResponse(
            cypher="MATCH (n) RETURN n LIMIT 1",
            rows=[],
            count=0,
        )
    try:
        cypher, params = wrap_kg_query(req.question)
    except UnsupportedQueryError:
        raise HTTPException(
            status_code=422,
            detail=UnsupportedQueryDetail(
                reason="unsupported_question",
                supported_patterns=list(SUPPORTED_PATTERNS),
            ).model_dump(),
        )
    with driver.session() as session:
        rows = [r.data() for r in session.run(cypher, **params)]
    return KGResponse(cypher=cypher, rows=rows, count=len(rows))


@app.post("/rag/answer", response_model=RAGResponse)
def rag_answer(req: RAGRequest) -> RAGResponse:
    weaviate_client = getattr(app.state, "weaviate_client", None)
    generator = getattr(app.state, "generator", None)
    if weaviate_client is None or generator is None:
        return RAGResponse(
            answer="I cannot answer this from the available sources",
            citations=[],
            confidence=0.0,
            retrieved=[],
        )
    result = compose_rag(req.question, weaviate_client, generator, k=req.k)
    return RAGResponse(**result)