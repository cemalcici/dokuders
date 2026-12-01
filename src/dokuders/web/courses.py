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
from dokuders.web.curriculum import (
    ModuleView, PageLink, covered_topic, document_url, glossary_table, missing_topic, module_card,
)

COURSE_PATH = "/yeni-kurs"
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


def background_form() -> rx.Component:
    """İsteğe bağlı yükleme ve metin formlarını, varsa beyan özetiyle gösterir."""
    return rx.accordion.root(
        rx.accordion.item(
            header="Özgeçmişini ekle (isteğe bağlı)",
            content=rx.vstack(
                rx.text("PDF · En fazla 2 MB ve 20 sayfa", size="2"),
                rx.flex(
                    rx.upload(
                        rx.button("PDF seç", type="button", variant="outline", disabled=CourseState.busy),
                        id=PDF_UPLOAD, accept={"application/pdf": [".pdf"]}, max_files=1,
                        max_size=MAX_PDF_BYTES, multiple=False, disabled=CourseState.busy,
                    ),
                    rx.button(
                        "PDF’den beyanları çıkar", type="button", variant="soft",
                        on_click=CourseState.import_pdf(rx.upload_files_chunk(upload_id=PDF_UPLOAD)),
                        disabled=CourseState.busy | (rx.selected_files(PDF_UPLOAD).length() == 0),
                    ),
                    gap="3", align="center", wrap="wrap",
                ),
                rx.foreach(rx.selected_files(PDF_UPLOAD), lambda name: rx.text(name, size="2")),
                rx.form(
                    rx.vstack(
                        rx.el.label("Veya özgeçmişini yapıştır", html_for="background"),
                        rx.text_area(id="background", name="background", max_length=MAX_TEXT_CHARS, rows="4"),
                        rx.button("Metinden beyanları çıkar", type="submit", variant="soft", disabled=CourseState.busy),
                        align="stretch",
                    ),
                    on_submit=CourseState.import_text, width="100%",
                ),
                rx.cond(
                    CourseState.claims.length() > 0,
                    rx.vstack(
                        rx.heading("Beyan (doğrulanmadı)", size="4"),
                        rx.foreach(CourseState.claims, lambda claim: rx.text(claim)),
                        spacing="1",
                    ),
                ),
                align="stretch", spacing="3",
            ),
        ),
        collapsible=True, type="single", width="100%",
    )


def course_form() -> rx.Component:
    """Hedefi, belge kaynağını ve modeli seçerek yeni kurs başlatır."""
    return rx.form(
        rx.vstack(
            rx.el.label("Ne öğrenmek istiyorsun?", html_for="goal"),
            rx.text_area(
                id="goal", name="goal", rows="4", max_length=2000,
                placeholder="Örneğin, PySpark ile birim testi yazmayı öğrenmek istiyorum.",
            ),
            rx.el.label("Doküman kaynağı (isteğe bağlı)", html_for="source"),
            rx.select.root(
                rx.select.trigger(id="source"),
                rx.select.content(
                    rx.select.item("Otomatik seç", value=AUTO_SOURCE),
                    rx.foreach(CourseState.sources, lambda source: rx.select.item(source.label, value=source.value)),
                ),
                name="source", default_value=AUTO_SOURCE,
            ),
            rx.button("Başlat", type="submit", disabled=CourseState.busy),
            align="stretch", spacing="3",
        ),
        on_submit=CourseState.start, width="100%",
    )


def start_view() -> rx.Component:
    """Kurs formundan önce model seçimini ve özgeçmiş ekleme seçeneğini gösterir."""
    return rx.card(
        rx.vstack(
            rx.el.label("Model", html_for="model"),
            rx.select(
                ALLOWED_LLMS, id="model", value=CourseState.model, on_change=CourseState.select_model,
            ),
            background_form(),
            course_form(),
            align="stretch", spacing="4",
        ),
        width="100%",
    )


def question_card() -> rx.Component:
    """Numaralı soruyu, gerekçesini ve cevap seçeneklerini gösterir."""
    return rx.card(
        rx.vstack(
            rx.text("Soru ", CourseState.question_number, size="2", weight="bold", color_scheme="teal"),
            rx.heading(CourseState.question, size="5"),
            rx.text(CourseState.why, size="2", color_scheme="gray"),
            rx.foreach(
                CourseState.options,
                lambda option: rx.button(
                    option.label, variant="soft", width="fit-content", white_space="normal", height="auto",
                    min_height="2rem", text_align="left", disabled=CourseState.busy,
                    on_click=CourseState.submit_answer(CourseState.course_id, CourseState.question_number, option.value),
                ),
            ),
            rx.cond(
                CourseState.can_retry_answer,
                rx.button(
                    "Cevabı yeniden gönder", variant="outline", disabled=CourseState.busy,
                    on_click=CourseState.submit_answer(CourseState.course_id, CourseState.question_number, None),
                ),
            ),
            rx.form(
                rx.vstack(
                    rx.el.label("Başka", html_for="other"),
                    rx.input(id="other", name="other", max_length=500),
                    rx.button("Cevabı gönder", type="submit", disabled=CourseState.busy),
                    align="stretch",
                ),
                key=CourseState.question_number.to_string(),
                on_submit=lambda form: CourseState.submit_answer(
                    CourseState.course_id, CourseState.question_number, form.to(dict[str, str])["other"],
                ),
            ),
            align="stretch", spacing="3",
        ),
        width="100%",
    )


def proposal_view() -> rx.Component:
    """Kapsamı ve müfredatı gösterir, öneri numarasıyla karar alır."""
    return rx.vstack(
        rx.text("Öneri ", CourseState.proposal_number, size="2", color_scheme="teal", weight="bold"),
        rx.cond(CourseState.step_message, rx.callout(CourseState.step_message, color_scheme="amber")),
        rx.heading("Kapsam raporu", size="5"),
        rx.foreach(CourseState.covered, covered_topic),
        rx.cond(
            CourseState.missing.length() > 0,
            rx.vstack(
                rx.heading("Dokümanda yok", size="4"),
                rx.foreach(CourseState.missing, missing_topic),
                width="100%",
            ),
        ),
        rx.cond(CourseState.scope_notes, rx.text(CourseState.scope_notes)),
        rx.heading("Müfredat", size="5"),
        rx.foreach(CourseState.modules, module_card),
        glossary_table(CourseState.glossary),
        rx.button(
            "Onayla", width="fit-content", disabled=CourseState.busy,
            on_click=CourseState.decide(CourseState.course_id, CourseState.proposal_number, "approve", ""),
        ),
        rx.form(
            rx.vstack(
                rx.el.label("Neyin değişmesini istersin?", html_for="feedback"),
                rx.text_area(id="feedback", name="feedback", max_length=2000),
                rx.button("Değişiklik iste", type="submit", variant="soft", disabled=CourseState.busy),
                align="stretch",
            ),
            key=CourseState.proposal_number.to_string(),
            on_submit=lambda form: CourseState.decide(
                CourseState.course_id, CourseState.proposal_number, "reject", form.to(dict[str, str])["feedback"],
            ),
        ),
        spacing="4", align="stretch", width="100%",
    )


def active_course() -> rx.Component:
    """Görüşmenin, ilerlemenin veya hazır kursun geçerli görünümünü seçer."""
    state = CourseState
    return rx.vstack(
        rx.link("Başka bir kurs başlat", href=COURSE_PATH, size="2"),
        rx.cond(
            (state.progress != "") | (state.status == "designing") | (state.status == "ingesting"),
            rx.flex(
                rx.cond((state.status == "designing") | (state.status == "ingesting"), rx.spinner()),
                rx.text(
                    rx.cond(
                        state.progress, state.progress,
                        rx.cond(state.status == "designing", "Kurs tasarlanıyor", "Belgeler yükleniyor"),
                    ),
                    size="2", role="status",
                ),
                gap="2", align="center",
            ),
        ),
        rx.match(
            state.status,
            ("question", question_card()),
            ("proposal", proposal_view()),
            ("ready", rx.vstack(
                rx.heading(state.title, size="6"),
                rx.badge("Hazır", color_scheme="green"),
                rx.link("Kursa git", href=f"/kurs/{state.course_id}"),
                rx.foreach(state.modules, module_card),
                glossary_table(state.glossary),
                width="100%", align="stretch", spacing="4",
            )),
            ("resuming", rx.vstack(
                rx.cond(state.saved_answer, rx.vstack(rx.text("Kaydedilen cevap", size="2"), rx.text(state.saved_answer))),
                rx.button("Görüşmeye devam et", on_click=state.recover, disabled=state.busy),
            )),
            ("error", "expired", rx.vstack(
                rx.callout(state.step_message, color_scheme="red"),
                rx.button(
                    rx.cond(state.is_design, "Yeniden başlat", "Görüşmeyi yeniden başlat"),
                    on_click=state.recover, disabled=state.busy,
                ),
            )),
            rx.fragment(),
        ),
        align="stretch", spacing="4", width="100%",
    )


def page() -> rx.Component:
    """Yeni kurs sayfasını doğrulanmamış beyanlar ve canlı ilerlemeyle sunar."""
    return rx.vstack(
        rx.heading("Yeni kurs", size="8", as_="h1"),
        rx.cond(
            CourseState.busy,
            rx.flex(rx.spinner(), rx.text(CourseState.busy_text, size="2"), spacing="2", align="center", role="status"),
        ),
        rx.cond(CourseState.warning, rx.callout(CourseState.warning, color_scheme="amber", role="alert")),
        rx.cond(CourseState.error, rx.callout(CourseState.error, color_scheme="red", role="alert")),
        rx.cond(
            CourseState.poll_failed,
            rx.button(
                "Yeniden sorgula", variant="soft", width="fit-content", on_click=CourseState.load(False),
                disabled=CourseState.busy,
            ),
        ),
        rx.cond(CourseState.course_id, active_course(), start_view()),
        align="stretch", spacing="5", width="100%",
    )
