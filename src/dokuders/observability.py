"""Phoenix izlerini kurar ve özel girdilerin izlenmesini engeller."""

import logging
from contextlib import contextmanager

from langsmith import tracing_context

from dokuders.api.learner import LearnerContext
from dokuders.config import PHOENIX_URL
from dokuders.memory import tracing_allowed

try:
    from openinference.instrumentation.langchain import LangChainInstrumentor
    from phoenix.otel import register
except ImportError:
    register = None

logger = logging.getLogger(__name__)


def setup_tracing() -> None:
    """İsteğe bağlı Phoenix kurulumunu dener ve API'nin açılmasını engellemez."""
    if register is None:
        logger.info("Phoenix izleme paketleri yüklenmemiş.")
        return
    try:
        instrumentor = LangChainInstrumentor()
        if not instrumentor.is_instrumented_by_opentelemetry:
            provider = register(
                project_name="dokuders", endpoint=f"{PHOENIX_URL.rstrip('/')}/v1/traces",
                auto_instrument=False, batch=True, verbose=False,
            )
            instrumentor.instrument(tracer_provider=provider)
    except Exception as error:
        logger.warning("Phoenix izleme kurulamadı (%s).", type(error).__name__)


@contextmanager
def private_call():
    """Özel girdi işlenirken OpenInference ve LangSmith izlerini kapatır."""
    with tracing_context(enabled=False):
        try:
            from openinference.instrumentation import suppress_tracing
        except ImportError:
            yield
        else:
            with suppress_tracing():
                yield


@contextmanager
def traced_for(ctx: LearnerContext):
    """Sahip çağrılarını izlemeye açık bırakır, ziyaretçi çağrılarını gizler."""
    if tracing_allowed(ctx.kind):
        yield
    else:
        with private_call():
            yield
