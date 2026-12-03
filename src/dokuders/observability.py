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


class _PrivateRuntimeLogs(logging.Filter):
    """Çerçeve hatalarında olay gövdesini, başlıkları ve traceback metnini atar."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Uvicorn'un normal açılış mesajı dışında sabit bir hata kaydı bırakır."""
        if record.levelno < logging.WARNING or (record.name == "uvicorn.error" and not record.exc_info):
            return True
        error_type = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else "ayrıntı gizlendi"
        record.msg, record.args = "Çalışma zamanı bildirimi (%s).", (error_type,)
        record.exc_info = record.exc_text = record.stack_info = None
        return True


_private_runtime_logs = _PrivateRuntimeLogs()


def setup_private_runtime_logs() -> None:
    """Reflex ve taşıma katmanının ham istemci girdisi yazan kayıtlarını süzer.

    Reflex'in varsayılan hata işleyicileri ve WebSocket uyarıları, uygulama
    servisleri kendi hatalarını maskelediğinde bile bu girdileri yazabilir.
    Filtre yalnız bu çerçeve günlüklerine takılır.
    """
    for name in (
        "reflex.app", "reflex_base.event.processor.base_state_processor",
        "reflex_base.event.processor.event_processor", "socketio.server", "socketio.async_server",
        "engineio.server", "engineio.async_server", "uvicorn.error",
    ):
        logging.getLogger(name).addFilter(_private_runtime_logs)


def setup_tracing() -> None:
    """İsteğe bağlı Phoenix kurulumunu dener ve API'nin açılmasını engellemez.

    `PHOENIX_URL` boşsa (üretimde Phoenix yok, sunucu belleği dar) izleme hiç kurulmaz;
    böylece olmayan bir adrese iz göndermeye çalışan uyarılar da oluşmaz.
    """
    if not PHOENIX_URL:
        logger.info("Phoenix izleme kapalı (PHOENIX_URL boş).")
        return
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
