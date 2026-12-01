"""Yeni kurs sayfasında öğrenciyle görüşür ve müfredat onayını yönetir."""

import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass

import reflex as rx
from fastapi import HTTPException
from pydantic import ValidationError

from dokuders.api import courses as service
from dokuders.api.background import MAX_PDF_BYTES, MAX_TEXT_CHARS, validate_pdf, validate_text
from dokuders.api.learner import resolve_learner
from dokuders.config import ALLOWED_LLMS
from dokuders.learners import BackgroundRole, BackgroundSummary
from dokuders.lessons.schemas import CoveredTopic, GlossaryEntry, MissingTopic
from dokuders.web.curriculum import ModuleView, PageLink, coverage_report, document_url, glossary_table, module_card
from dokuders.web.ui import (
    NEW_COURSE_PATH, alert, busy_line, chip, empty_state, link_button, page_container, page_header, section_title,
    skeleton_lines,
)

COURSE_PATH = NEW_COURSE_PATH
AUTO_SOURCE = "auto"
PDF_UPLOAD = "ozgecmis"
WORKING = {"designing", "ingesting"}


@dataclass
class Choice:
    """Bir seçim değerini ve kullanıcıya gösterilecek etiketini taşır."""

    value: str
    label: str


def claim_lines(summary: BackgroundSummary) -> list[str]:
    """Doğrulanmamış mesleki beyanları özet sırasıyla biçimlendirir."""
    lines = [summary.headline]
    for item in [*summary.roles, *summary.claimed_skills]:
        parts = [item.title if isinstance(item, BackgroundRole) else item.name]
        if item.years is not None:
            parts.append(f"{item.years:g} yıl")
        if not isinstance(item, BackgroundRole) and item.level:
            parts.append(item.level)
        lines.append(" · ".join(parts))
    if summary.tools:
        lines.append("Araçlar · " + ", ".join(summary.tools))
    if summary.languages:
        lines.append("Diller · " + ", ".join(summary.languages))
    return lines


def error_message(error: Exception) -> str:
    """İşlem hatasını hassas girdi ve bağlantı ayrıntıları olmadan gösterir."""
    if isinstance(error, HTTPException) and isinstance(error.detail, str):
        return error.detail
    if isinstance(error, ValidationError):
        return "Alanları kontrol et ve tekrar dene."
    return "İşlem tamamlanamadı. Biraz sonra tekrar dene."


def call_service(identity, operation, *args, **kwargs):
    """Kilit altında alınan kimlik bilgileriyle servis işlemini çalıştırır."""
    return operation(*args, ctx=resolve_learner(**identity), **kwargs)


class CourseState(rx.State):
    """Kursun tarayıcıda gösterilen adımını ve sunucuya özel bağlamını tutar."""

    # shortcut: Oturum verme ve BYOK anahtarını alma F14'te arayüze eklenecek.
    session_token: str = rx.Cookie(name="dokuders_session", path=os.getenv("DOKUDERS_FRONTEND_PATH") or "/")
    _openrouter_key: str = ""
    _poll_generation: int = 0
    _pending_answer: str = ""

    course_id: int = 0
    model: str = ALLOWED_LLMS[0]
    sources: list[Choice] = []
    claims: list[str] = []
    busy: bool = False
    busy_text: str = ""
    status: str = "form"
    warning: str = ""
    error: str = ""
    step_message: str = ""
    is_design: bool = False
    poll_failed: bool = False

    question_number: int = 0
    question: str = ""
    why: str = ""
    options: list[Choice] = []
    can_retry_answer: bool = False
    saved_answer: str = ""

    progress: str = ""
    proposal_number: int = 0
    covered: list[CoveredTopic] = []
    missing: list[MissingTopic] = []
    scope_notes: str = ""
    title: str = ""
    modules: list[ModuleView] = []
    glossary: list[GlossaryEntry] = []

    def _identity(self):
        """Servis çağrısı için oturum, anahtar ve modelin anlık değerlerini alır."""
        return {"session": self.session_token or None, "visitor_key": self._openrouter_key or None, "model": self.model}

    def _set_busy(self, text: str):
        """İşlem başlamadan önce meşgul göstergesini hazırlar."""
        self.busy = True
        self.busy_text = text

    @asynccontextmanager
    async def _busy_work(self):
        """İşlem bitince meşgul göstergesini kaldırır ve varsa hatayı gösterir."""
        message = ""
        try:
            yield
        except Exception as error:
            message = error_message(error)
        finally:
            async with self:
                if message:
                    self.error = message
                self.busy = False
                self.busy_text = ""

    def _clear_alerts(self):
        """Yeni işlemden önce önceki uyarı ve hatayı kaldırır."""
        self.warning = self.error = ""

    def _show_step(self, step: dict, *, design: bool = False):
        """Servis adımını arayüzün gösterdiği alanlara aktarır."""
        self.status = step["status"]
        self.is_design = design
        self.step_message = step.get("message") or step.get("error") or ""
        self.saved_answer = step.get("answer") or ""
        if self.status == "question":
            question = step["question"]
            self.question_number = question["number"]
            self.question = question["question"]
            self.why = question["why"]
            self.options = [
                Choice(option, f"{option} (Önerilen)" if index == question["suggested"] else option)
                for index, option in enumerate(question["options"])
            ]
        self.can_retry_answer = False
        self._pending_answer = ""
        progress = step.get("progress", [])
        self.progress = progress[-1]["text"] if progress else ""
        if self.status in {"proposal", "ready"}:
            content = step["curriculum"] if self.status == "proposal" else step["course_tree"]
            report = (step if self.status == "proposal" else content).get("scope_report") or {}
            titles = {page["url"]: page["title"] for topic in report.get("covered", []) for page in topic["pages"]}
            self.proposal_number = step.get("proposal_number", 0)
            self.title = content.get("title", "")
            self.covered = [CoveredTopic.model_validate(topic) for topic in report.get("covered", [])]
            self.missing = [MissingTopic.model_validate(topic) for topic in report.get("missing", [])]
            self.scope_notes = report.get("notes", "")
            self.modules = [
                ModuleView(
                    module["title"], module["summary"],
                    [f'{lesson["title"]} · {lesson["objective"]}' if lesson.get("objective") else lesson["title"]
                     for lesson in module["lessons"]],
                    [PageLink(titles.get(url, url), document_url(url)) for url in dict.fromkeys(module["page_urls"])],
                    module.get("ingested_at") is not None,
                ) for module in content["modules"]
            ]
            self.glossary = [
                GlossaryEntry(
                    term=entry["term"], explanation=entry["explanation"],
                    source_url=document_url(entry["source_url"]) or None,
                )
                for entry in content["glossary"]
            ]

    @rx.event(background=True)
    async def load(self, navigation: bool):
        """URL'deki kursu veya kaynakları yükler, sayfa geçişinde süren işlemi bekler."""
        while True:
            async with self:
                if not self.busy:
                    self._clear_alerts()
                    self.poll_failed = False
                    saved = self.router.url.query_parameters.get("course", "")
                    course_id = int(saved) if saved.isascii() and saved.isdigit() and len(saved) <= 10 else 0
                    self._poll_generation += 1
                    if course_id != self.course_id:
                        self._show_step({"status": "loading" if course_id else "form"})
                    self.course_id = course_id
                    identity = self._identity()
                    self._set_busy("Kurs yükleniyor…" if course_id else "Kaynaklar yükleniyor…")
                    break
                if not navigation:
                    return None
            await asyncio.sleep(0.1)

        async with self._busy_work():
            try:
                if not course_id:
                    sources = await asyncio.to_thread(service.list_sources)
                    async with self:
                        self.sources = [Choice(source["slug"], source["name"]) for source in sources]
                        self.status = "form"
                    return None
                step = await asyncio.to_thread(call_service, identity, service.course_step, course_id)
                design = step["status"] == "designing"
                if design:
                    step = await asyncio.to_thread(call_service, identity, service.get_design, course_id)
                async with self:
                    return self._after_step(step, design=design)
            except Exception:
                async with self:
                    self.poll_failed = True
                raise
        return None

    @rx.event
    def select_model(self, model: str):
        """Sonraki kurs ve özgeçmiş işlemlerinde seçili modeli kullanır."""
        if model in ALLOWED_LLMS:
            self.model = model

    @rx.event(background=True)
    async def start(self, form: dict[str, str]):
        """Hedef ve kaynakla ilk kurs adımını açıp kimliği URL'ye yazar."""
        async with self:
            if self.busy or self.course_id:
                return None
            self._clear_alerts()
            goal = form.get("goal", "")
            if not goal.strip():
                self.warning = "Önce ne öğrenmek istediğini yaz."
                return None
            source = form.get("source", AUTO_SOURCE)
            identity = self._identity()
            url = self.router.url
            self._set_busy("Ajan düşünüyor…")

        async with self._busy_work():
            request = service.CourseRequest(goal=goal, source_slug=None if source == AUTO_SOURCE else source)
            step = await asyncio.to_thread(call_service, identity, service.start_course, request)
            async with self:
                self.course_id = step["course_id"]
                self._show_step(step)
                if self.router.url == url:
                    return rx.redirect(f"{COURSE_PATH}?course={self.course_id}", replace=True)

    @rx.event(background=True)
    async def submit_answer(self, course_id: int, number: int, answer: str | None):
        """Ekrandaki soru numarasıyla cevap verir ve yeniden denemeye izin verir."""
        async with self:
            if self.busy or course_id != self.course_id or self.status != "question" or number != self.question_number:
                return None
            self._clear_alerts()
            if answer is None:
                answer = self._pending_answer
            if not answer.strip():
                self.warning = "Cevabını yaz."
                return None
            try:
                request = service.AnswerRequest(number=number, answer=answer)
            except ValidationError as error:
                self.error = error_message(error)
                return None
            self._pending_answer = request.answer
            identity = self._identity()
            self._set_busy("Cevabın işleniyor…")

        async with self._busy_work():
            try:
                step = await asyncio.to_thread(call_service, identity, service.course_step, course_id, answer=request)
                async with self:
                    return self._after_step(step)
            except Exception:
                async with self:
                    self.can_retry_answer = bool(self._pending_answer)
                raise

    def _after_step(self, step: dict, *, design: bool = False):
        """İşlemden sonraki adımı açar ve gereken durumlarda izlemeyi başlatır."""
        self.poll_failed = False
        self._show_step(step, design=design or step["status"] in WORKING)
        if self.status in WORKING:
            return CourseState.poll_design(self.course_id)
        return None

    @rx.event(background=True)
    async def recover(self):
        """Kaydedilen cevaptan devam eder veya başarısız kurs adımını yeniden başlatır."""
        async with self:
            if self.busy or not self.course_id or self.status not in {"resuming", "expired", "error"}:
                return None
            self._clear_alerts()
            course_id, design = self.course_id, self.is_design
            identity = self._identity()
            resume = self.status == "resuming"
            operation = service.course_step if resume else (
                service.restart_design if design else service.restart_grilling
            )
            self._set_busy("Ajan düşünüyor…")

        async with self._busy_work():
            kwargs = {"resume": True} if resume else {}
            step = await asyncio.to_thread(call_service, identity, operation, course_id, **kwargs)
            async with self:
                return self._after_step(step, design=design)

    @rx.event(background=True)
    async def decide(self, course_id: int, number: int, decision: str, message: str = ""):
        """Görünen öneriyi onaylar veya yazılı düzeltme isteği gönderir."""
        async with self:
            if self.busy or self.course_id != course_id or self.status != "proposal" or self.proposal_number != number:
                return None
            self._clear_alerts()
            if decision == "reject" and not message.strip():
                self.warning = "Neyin değişmesini istediğini yaz."
                return None
            identity = self._identity()
            self._set_busy("Ajan düşünüyor…")

        async with self._busy_work():
            request = service.DecisionRequest(decision=decision, message=message or None, proposal_number=number)
            step = await asyncio.to_thread(call_service, identity, service.decide, course_id, request)
            async with self:
                return self._after_step(step, design=True)

    @rx.event(background=True)
    async def poll_design(self, course_id: int):
        """Tasarım durumunu sekme ve kurs etkin kaldığı sürece WebSocket'e aktarır."""
        from dokuders.web.app import app

        async with self:
            if self.course_id != course_id or self.status not in WORKING:
                return
            self._poll_generation += 1
            generation = self._poll_generation
            session = self.router.session
            route = self.router.url.path.rstrip("/")

        def watching():
            """Kurs, sayfa ve özgün WebSocket bağlantısının hâlâ etkinliğini denetler."""
            namespace = app.event_namespace
            return (
                generation == self._poll_generation and self.course_id == course_id
                and self.router.url.path.rstrip("/") == route
                and namespace is not None and namespace.token_to_sid.get(session.client_token) == session.session_id
            )

        while True:
            async with self:
                if not watching() or self.status not in WORKING:
                    return
                identity = self._identity()

            try:
                step = await asyncio.to_thread(call_service, identity, service.get_design, course_id)
            except Exception as error:
                async with self:
                    if watching():
                        self.error = error_message(error)
                        self.poll_failed = True
                return
            async with self:
                if not watching():
                    return
                self._show_step(step, design=True)
                if self.status not in WORKING:
                    return
            await asyncio.sleep(1.5)

    @rx.event(background=True)
    async def import_text(self, form: dict[str, str]):
        """Yapıştırılan özgeçmişi state'e almadan beyan servisine iletir."""
        async with self:
            if self.busy:
                return
            self._clear_alerts()
            raw = form.get("background", "")
            if not raw.strip():
                self.warning = "Bir PDF yükle veya özgeçmiş metnini yapıştır."
                return
            identity = self._identity()
            self._set_busy("Özgeçmiş okunuyor…")

        async with self._busy_work():
            summary = await asyncio.to_thread(call_service, identity, service.import_background, raw=validate_text(raw))
            async with self:
                self.claims = claim_lines(summary)

    @rx.event(background=True)
    async def import_pdf(self, chunks: rx.UploadChunkIterator):
        """PDF'yi geçici dosya açmadan sınırlar ve yalnız beyan özetini gösterir."""
        async with self:
            if self.busy:
                return
            self._clear_alerts()
            identity = self._identity()
            self._set_busy("Özgeçmiş okunuyor…")

        async with self._busy_work():
            data = bytearray()
            # shortcut: Reflex _upload gövde sınırı sunmuyor. F14'te nginx 3 MB, bu işleyici PDF için 2 MB uygular.
            async for chunk in chunks:
                if len(data) + len(chunk.data) > MAX_PDF_BYTES:
                    raise HTTPException(413, "PDF en fazla 2 MB olabilir.")
                if chunk.offset != len(data):
                    raise HTTPException(400, "Tek bir PDF dosyası gönder.")
                data.extend(chunk.data)
            raw = validate_pdf(bytes(data))
            summary = await asyncio.to_thread(call_service, identity, service.import_background, raw=raw)
            async with self:
                self.claims = claim_lines(summary)


def field_label(text: str, html_for: str, hint: str | None = None) -> rx.Component:
    """Form alanı için görünür etiket ve isteğe bağlı kısa açıklama."""
    return rx.flex(
        rx.el.label(rx.text(text, size="2", weight="medium"), html_for=html_for),
        rx.text(hint, size="1", color_scheme="gray") if hint else rx.fragment(),
        justify="between", align="baseline", spacing="2", wrap="wrap",
    )


def background_form() -> rx.Component:
    """İsteğe bağlı yükleme ve metin formlarını, varsa beyan özetiyle gösterir."""
    return rx.accordion.root(
        rx.accordion.item(
            header=rx.flex(rx.icon("file-user", size=16, aria_hidden="true"),
                           "Özgeçmişini ekle (isteğe bağlı)", spacing="2", align="center"),
            content=rx.flex(
                rx.text("Beyanların grilling'i kısaltmak için kullanılır, doğrulanmış bilgi sayılmaz.",
                        size="2", color_scheme="gray"),
                rx.upload(
                    rx.flex(
                        rx.icon("upload", size=20, color="var(--accent-11)", aria_hidden="true"),
                        rx.button("PDF seç", type="button", variant="outline", size="2", disabled=CourseState.busy),
                        rx.text("veya dosyayı buraya bırak", size="1", color_scheme="gray"),
                        rx.text("PDF · En fazla 2 MB ve 20 sayfa", size="1", color_scheme="gray"),
                        direction="column", align="center", spacing="1",
                    ),
                    id=PDF_UPLOAD, accept={"application/pdf": [".pdf"]}, max_files=1,
                    max_size=MAX_PDF_BYTES, multiple=False, disabled=CourseState.busy,
                    border="1px dashed var(--gray-a7)", border_radius="var(--radius-3)", padding="1.25rem",
                    background="var(--gray-a2)",
                ),
                rx.flex(
                    rx.foreach(rx.selected_files(PDF_UPLOAD), lambda name: chip(name, icon="file")),
                    rx.button(
                        rx.icon("scan-text", size=14), "PDF’den beyanları çıkar", type="button", variant="soft",
                        on_click=CourseState.import_pdf(rx.upload_files_chunk(upload_id=PDF_UPLOAD)),
                        disabled=CourseState.busy | (rx.selected_files(PDF_UPLOAD).length() == 0),
                    ),
                    spacing="3", align="center", wrap="wrap",
                ),
                rx.form(
                    rx.flex(
                        field_label("Veya özgeçmişini yapıştır", "background"),
                        rx.text_area(id="background", name="background", max_length=MAX_TEXT_CHARS, rows="4"),
                        rx.button("Metinden beyanları çıkar", type="submit", variant="soft", disabled=CourseState.busy,
                                  width="fit-content"),
                        direction="column", spacing="2",
                    ),
                    on_submit=CourseState.import_text, width="100%",
                ),
                rx.cond(
                    CourseState.claims.length() > 0,
                    rx.callout.root(
                        rx.callout.icon(rx.icon("user-round-search", size=16)),
                        rx.flex(
                            rx.text("Beyan (doğrulanmadı)", weight="bold", size="2"),
                            rx.foreach(CourseState.claims, lambda claim: rx.text(claim, size="2")),
                            direction="column", spacing="1",
                        ),
                        color_scheme="gray", variant="surface",
                    ),
                ),
                direction="column", spacing="3",
            ),
            value="cv",
        ),
        collapsible=True, type="single", width="100%", variant="ghost",
    )


def course_form() -> rx.Component:
    """Hedefi, belge kaynağını ve modeli seçerek yeni kurs başlatır."""
    return rx.form(
        rx.flex(
            field_label("Ne öğrenmek istiyorsun?", "goal"),
            rx.text_area(
                id="goal", name="goal", rows="4", max_length=2000, size="3",
                placeholder="Örneğin, PySpark ile birim testi yazmayı öğrenmek istiyorum.",
            ),
            rx.flex(
                field_label("Doküman kaynağı", "source", "İsteğe bağlı"),
                rx.select.root(
                    rx.select.trigger(id="source", width="100%"),
                    rx.select.content(
                        rx.select.item("Otomatik seç", value=AUTO_SOURCE),
                        rx.foreach(CourseState.sources,
                                   lambda source: rx.select.item(source.label, value=source.value)),
                    ),
                    name="source", default_value=AUTO_SOURCE,
                ),
                direction="column", spacing="2",
            ),
            rx.button(rx.icon("sparkles", size=16), "Başlat", type="submit", size="3",
                      disabled=CourseState.busy, loading=CourseState.busy),
            direction="column", spacing="4",
        ),
        on_submit=CourseState.start, width="100%",
    )


def start_view() -> rx.Component:
    """Kurs formundan önce model seçimini ve özgeçmiş ekleme seçeneğini gösterir."""
    return rx.card(
        rx.flex(
            rx.flex(
                field_label("Model", "model", "OpenRouter"),
                rx.select(ALLOWED_LLMS, id="model", value=CourseState.model, on_change=CourseState.select_model,
                          width="100%"),
                direction="column", spacing="2",
            ),
            rx.box(background_form(), border="1px solid var(--gray-a5)", border_radius="var(--radius-3)"),
            rx.separator(size="4"),
            course_form(),
            direction="column", spacing="4",
        ),
        size="3", width="100%",
    )


STAGES = [
    ("message-circle-question", "Görüşme"),
    ("pencil-ruler", "Tasarım"),
    ("list-checks", "Onay"),
    ("download", "Belgeler"),
    ("graduation-cap", "Hazır"),
]


def stage_index() -> rx.Var[int]:
    """Kurs durumunu aşama numarasına çevirir; hata, kaldığı aşamada gösterilir."""
    state = CourseState
    return rx.match(
        state.status,
        ("question", 1), ("resuming", 1), ("designing", 2), ("proposal", 3), ("ingesting", 4), ("ready", 6),
        ("loading", 0),
        rx.cond(state.is_design, 2, 1),
    ).to(int)


def stage_step(number: int, icon: str, label: str, current) -> rx.Component:
    """Aşama çizelgesinde tek adımı tamamlandı, etkin veya bekliyor olarak çizer."""
    failed = (CourseState.status == "error") | (CourseState.status == "expired")
    active = current == number
    done = current > number
    return rx.flex(
        rx.center(
            rx.cond(done, rx.icon("check", size=14), rx.cond(active & failed, rx.icon("x", size=14),
                                                            rx.icon(icon, size=14))),
            class_name="dd-step-dot",
            background=rx.cond(done, "var(--accent-9)", rx.cond(active, rx.cond(failed, "var(--red-9)",
                                                                                 "var(--accent-a4)"), "var(--gray-a3)")),
            color=rx.cond(done | (active & failed), "white", rx.cond(active, "var(--accent-11)", "var(--gray-11)")),
        ),
        rx.text(label, size="2", weight=rx.cond(active, "bold", "regular"),
                color=rx.cond(active | done, "var(--gray-12)", "var(--gray-11)")),
        spacing="2", align="center", class_name=rx.cond(active & ~failed, "dd-step-active", ""),
        aria_current=rx.cond(active, "step", "false"),
    )


def stage_tracker() -> rx.Component:
    """Kursun aşamalarını ve son ilerleme satırını canlı gösterir."""
    state = CourseState
    current = stage_index()
    working = (state.status == "designing") | (state.status == "ingesting")
    steps = []
    for number, (icon, label) in enumerate(STAGES, start=1):
        if number > 1:
            steps.append(rx.el.li(
                aria_hidden="true", flex="1", min_width="1rem", height="2px", border_radius="2px",
                background=rx.cond(current > number - 1, "var(--accent-9)", "var(--gray-a5)"),
                display=rx.breakpoints(initial="none", sm="block"),
            ))
        steps.append(rx.el.li(stage_step(number, icon, label, current)))
    return rx.card(
        rx.flex(
            rx.el.ol(
                *steps,
                style={"display": "flex", "flexWrap": "wrap", "alignItems": "center", "gap": "0.6rem 0.75rem",
                       "listStyle": "none", "margin": 0, "padding": 0},
                aria_label="Kurs aşamaları",
            ),
            rx.cond(
                (state.progress != "") | working,
                rx.flex(
                    rx.cond(working, rx.spinner(size="2"), rx.icon("activity", size=14, color="var(--gray-a9)")),
                    rx.text(
                        rx.cond(state.progress, state.progress,
                                rx.cond(state.status == "designing", "Kurs tasarlanıyor", "Belgeler yükleniyor")),
                        size="2", color_scheme="gray",
                    ),
                    spacing="2", align="center", role="status", padding_top="0.75rem",
                    border_top="1px solid var(--gray-a4)",
                ),
            ),
            direction="column", spacing="3",
        ),
        size="2",
    )


def question_card() -> rx.Component:
    """Numaralı soruyu, gerekçesini ve cevap seçeneklerini gösterir."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.badge(rx.icon("message-circle-question", size=12), "Soru ", CourseState.question_number,
                         size="2", radius="full"),
                rx.text("Tanışma görüşmesi", size="1", color_scheme="gray"),
                spacing="2", align="center",
            ),
            rx.heading(CourseState.question, as_="h2", size="6", line_height="1.3"),
            rx.flex(
                rx.icon("lightbulb", size=14, color="var(--gray-a9)", aria_hidden="true", flex_shrink="0",
                        margin_top="0.2rem"),
                rx.text(CourseState.why, size="2", color_scheme="gray"),
                spacing="2",
            ),
            rx.flex(
                rx.foreach(
                    CourseState.options,
                    lambda option: rx.button(
                        rx.icon(rx.cond(option.label != option.value, "star", "circle"), size=16, aria_hidden="true",
                                flex_shrink="0"),
                        rx.text(option.value, as_="span", flex="1", size="3"),
                        rx.cond(option.label != option.value,
                                rx.badge("Önerilen", radius="full", variant="solid", flex_shrink="0")),
                        variant=rx.cond(option.label != option.value, "soft", "surface"), size="3",
                        color_scheme=rx.cond(option.label != option.value, "teal", "gray"),
                        class_name="dd-option", data_suggested=rx.cond(option.label != option.value, "true", "false"),
                        disabled=CourseState.busy,
                        on_click=CourseState.submit_answer(CourseState.course_id, CourseState.question_number,
                                                           option.value),
                    ),
                ),
                direction="column", spacing="2",
            ),
            rx.cond(
                CourseState.can_retry_answer,
                rx.button(
                    rx.icon("rotate-ccw", size=14), "Cevabı yeniden gönder", variant="outline",
                    disabled=CourseState.busy, width="fit-content",
                    on_click=CourseState.submit_answer(CourseState.course_id, CourseState.question_number, None),
                ),
            ),
            rx.form(
                rx.flex(
                    field_label("Başka", "other", "Kendi cevabını yaz"),
                    rx.flex(
                        rx.input(id="other", name="other", max_length=500, size="3", flex="1", min_width="12rem"),
                        rx.button(rx.icon("send", size=14), "Cevabı gönder", type="submit", size="3",
                                  disabled=CourseState.busy),
                        spacing="2", wrap="wrap",
                    ),
                    direction="column", spacing="2",
                ),
                key=CourseState.question_number.to_string(),
                on_submit=lambda form: CourseState.submit_answer(
                    CourseState.course_id, CourseState.question_number, form.to(dict[str, str])["other"],
                ),
            ),
            direction="column", spacing="4",
        ),
        size="3", width="100%",
    )


def decision_panel() -> rx.Component:
    """Onay ve değişiklik isteğini öne çıkan bir kartta toplar."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.heading("Bu müfredatla devam edelim mi?", as_="h2", size="5"),
                rx.text("Onaydan sonra yalnız onaylanan modüllerin sayfaları yüklenir.", size="2",
                        color_scheme="gray"),
                direction="column", spacing="1",
            ),
            rx.button(
                rx.icon("check", size=18), "Onayla", size="3", width="fit-content", disabled=CourseState.busy,
                on_click=CourseState.decide(CourseState.course_id, CourseState.proposal_number, "approve", ""),
            ),
            rx.separator(size="4"),
            rx.form(
                rx.flex(
                    field_label("Neyin değişmesini istersin?", "feedback"),
                    rx.text_area(id="feedback", name="feedback", max_length=2000, rows="3"),
                    rx.button(rx.icon("pencil", size=14), "Değişiklik iste", type="submit", variant="soft",
                              disabled=CourseState.busy, width="fit-content"),
                    direction="column", spacing="2",
                ),
                key=CourseState.proposal_number.to_string(),
                on_submit=lambda form: CourseState.decide(
                    CourseState.course_id, CourseState.proposal_number, "reject", form.to(dict[str, str])["feedback"],
                ),
            ),
            direction="column", spacing="4",
        ),
        size="3", border="2px solid var(--accent-a7)",
    )


def proposal_view() -> rx.Component:
    """Kapsamı ve müfredatı gösterir, öneri numarasıyla karar alır."""
    return rx.flex(
        rx.flex(
            rx.badge("Öneri ", CourseState.proposal_number, radius="full", size="2", width="fit-content"),
            rx.cond(CourseState.title != "", rx.heading(CourseState.title, as_="h2", size="7")),
            direction="column", spacing="2",
        ),
        rx.cond(CourseState.step_message, alert(CourseState.step_message, tone="amber", icon="info", role="status")),
        coverage_report(CourseState.covered, CourseState.missing, CourseState.scope_notes),
        section_title("Müfredat", "list-tree",
                      rx.badge(CourseState.modules.length(), " modül", radius="full", color_scheme="gray")),
        rx.foreach(CourseState.modules, module_card),
        glossary_table(CourseState.glossary),
        decision_panel(),
        direction="column", spacing="5", width="100%",
    )


def ready_view() -> rx.Component:
    """Onaylanan ve belgeleri yüklenen kursu gösterir."""
    state = CourseState
    return rx.flex(
        rx.callout.root(
            rx.callout.icon(rx.icon("party-popper", size=18)),
            rx.flex(
                rx.flex(rx.text(state.title, weight="bold", size="4"), rx.badge("Hazır", color_scheme="green"),
                        spacing="2", align="center", wrap="wrap"),
                rx.text("Dersler sen açtıkça dokümandan yazılır.", size="2"),
                link_button("Kursa git", f"/kurs/{state.course_id}", trailing="arrow-right", size="3",
                            color_scheme="green", width="fit-content"),
                direction="column", spacing="2",
            ),
            color_scheme="green", variant="surface", size="3",
        ),
        rx.foreach(state.modules, module_card),
        glossary_table(state.glossary),
        direction="column", spacing="4", width="100%",
    )


def active_course() -> rx.Component:
    """Görüşmenin, ilerlemenin veya hazır kursun geçerli görünümünü seçer."""
    state = CourseState
    return rx.flex(
        stage_tracker(),
        rx.match(
            state.status,
            ("question", question_card()),
            ("proposal", proposal_view()),
            ("ready", ready_view()),
            ("resuming", empty_state(
                "history", "Görüşme yarıda kaldı", "Kaydedilen cevabınla kaldığın yerden devam edebilirsin.",
                rx.cond(state.saved_answer, rx.blockquote(state.saved_answer, size="2")),
                rx.button(rx.icon("play", size=14), "Görüşmeye devam et", on_click=state.recover,
                          disabled=state.busy),
            )),
            ("error", "expired", rx.card(rx.flex(
                alert(state.step_message),
                rx.button(
                    rx.icon("rotate-ccw", size=14),
                    rx.cond(state.is_design, "Yeniden başlat", "Görüşmeyi yeniden başlat"),
                    on_click=state.recover, disabled=state.busy, width="fit-content",
                ),
                direction="column", spacing="3",
            ), size="2")),
            ("designing", "ingesting", rx.card(skeleton_lines(4), size="3")),
            rx.fragment(),
        ),
        rx.link(rx.flex(rx.icon("plus", size=14), "Başka bir kurs başlat", spacing="1", align="center"),
                href=COURSE_PATH, size="2", width="fit-content"),
        direction="column", spacing="5", width="100%",
    )


def page() -> rx.Component:
    """Yeni kurs sayfasını doğrulanmamış beyanlar ve canlı ilerlemeyle sunar."""
    return page_container(
        page_header(
            "Yeni kurs",
            "Hedefini yaz; kısa bir görüşme, kapsam raporu ve senin onayınla dokümandan kurs hazırlanır.",
            "Kurs oluştur", "sparkles",
        ),
        rx.cond(CourseState.busy, busy_line(CourseState.busy_text)),
        rx.cond(CourseState.warning, alert(CourseState.warning, tone="amber", icon="triangle-alert")),
        rx.cond(CourseState.error, alert(CourseState.error)),
        rx.cond(
            CourseState.poll_failed,
            rx.button(
                rx.icon("refresh-cw", size=14), "Yeniden sorgula", variant="soft", width="fit-content",
                on_click=CourseState.load(False), disabled=CourseState.busy,
            ),
        ),
        rx.cond(CourseState.course_id, active_course(), start_view()),
        width="52rem",
    )
