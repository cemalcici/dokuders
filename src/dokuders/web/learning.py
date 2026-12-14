"""Kurs ağacını ve cevap anahtarı taşımayan ders bloklarını gösterir."""

import asyncio
import time
from dataclasses import dataclass, field

import reflex as rx

from dokuders.api import lessons as service
from dokuders.lessons.schemas import CoveredTopic, GlossaryEntry, MissingTopic
from dokuders.web.courses import (
    CourseState,
    access_bar,
    access_gate,
    call_service,
    delete_course_button,
)
from dokuders.web.curriculum import (
    DeferredTopic,
    PageLink,
    coverage_report,
    deferred_section,
    deferred_topics,
    document_url,
    glossary_table,
)
from dokuders.web.ui import (
    PATHS_PATH,
    PROFILE_PATH,
    alert,
    busy_line,
    chip,
    empty_state,
    inline_code,
    link_button,
    page_container,
    safe_markdown,
    section_title,
    skeleton_lines,
)

COURSE_ROUTE = "/kurs/[course_id]"
LESSON_ROUTE = "/kurs/[course_id]/ders/[lesson_id]"
_SUBMITTED = "Cevabın kaydedildi."
CHAT_LIMIT = 1000
POLL_LIMIT = 600
POLL_STOPPED = "Durum güncellenemedi, sayfayı yenile."


@dataclass
class LessonLink:
    """Kurs ağacındaki ders bağlantısını ve durumunu taşır."""

    href: str
    title: str
    status: str


@dataclass
class Module:
    """Kurs sayfasındaki modülü ve ders bağlantılarını taşır."""

    title: str
    summary: str
    lessons: list[LessonLink]


@dataclass
class Option:
    """Quiz seçeneğinin görünen metnini ve kullanılabilirliğini taşır."""

    text: str
    disabled: bool
    # Yalnız öğrencinin kendi denemelerinden gelir: "yanlis" denenip tutmayan, "dogru" çözen şıktır.
    mark: str = ""
    # Yalnız vitrinin çözümlü quiz örneğinde dolar; öğrencinin kendi dersinde boş kalır.
    explanation: str = ""


@dataclass
class LessonBlock:
    """Dört blok türünün çizim alanlarını ve öğrencinin etkileşim sonucunu taşır."""

    index: int
    kind: str
    markdown: str = ""
    sources: list[PageLink] = field(default_factory=list)
    question: str = ""
    options: list[Option] = field(default_factory=list)
    attempt_no: int = 0
    solved: bool = False
    feedback: str = ""
    code: str = ""
    language: str = ""
    predict_prompt: str = ""
    revealed: str = ""
    prompt: str = ""
    submitted: bool = False
    evaluation: str = "none"
    verdict: str = ""
    review: str = ""


@dataclass
class ChatMessage:
    """Ders sohbetinde bir öğrenci veya asistan mesajını kaynaklarıyla taşır."""

    role: str
    content: str
    sources: list[PageLink] = field(default_factory=list)


def chat_message(turn: dict) -> ChatMessage:
    """Servisin sohbet turunu yalnız gösterilecek alanlarla alır."""
    return ChatMessage(turn["role"], turn["content"], [
        PageLink(source.get("heading") or source["url"], document_url(source["url"]))
        for source in turn.get("sources") or []
    ])


class LearningState(CourseState):
    """Kurs görüşmesinin kimliğini kullanır, açık dersin öğrenci görünümünü tutar."""

    _visit: int = 0
    _poller: int = 0
    # Öğrencinin her yazımında artar; izleyici yazımdan önce başlamış okumasını bununla atar.
    _revision: int = 0
    _chat_visit: int = 0
    viewing_course: int = 0
    viewing_lesson: int = 0
    view_status: str = ""
    view_error: str = ""
    working: bool = False
    view_title: str = ""
    goal: str = ""
    course_modules: list[Module] = []
    course_glossary: list[GlossaryEntry] = []
    course_deferred: list[DeferredTopic] = []
    course_covered: list[CoveredTopic] = []
    course_missing: list[MissingTopic] = []
    course_notes: str = ""
    # Kurs bir rota aşamasıysa rota sayfası bağlantısı ve "Rota: aşama k/n" etiketi.
    path_link: str = ""
    path_label: str = ""
    # Kurs vitrinde yayımlı mı; yalnız sahip görür ve "Vitrine ekle / Vitrinden çıkar" ile değiştirir.
    is_showcase: bool = False
    showcase_busy: bool = False
    lesson_total: int = 0
    lesson_done: int = 0
    continue_href: str = ""
    module_title: str = ""
    objective: str = ""
    summary: str = ""
    adaptation_note: str = ""
    blocks: list[LessonBlock] = []
    quizzes: int = 0
    solved: int = 0
    exercise_count: int = 0
    exercise_done: bool = False
    completed: bool = False
    previous_href: str = ""
    next_href: str = ""
    generation_line: str = ""
    chat_mode: str = "normal"
    chat: list[ChatMessage] = []
    chat_pending: str = ""
    chat_busy: bool = False
    chat_error: str = ""
    chat_warning: str = ""

    def _show_course(self, data: dict):
        """Kurs başlığını, kapsamı, modülleri ve sözlüğü ekrana hazırlar."""
        self.view_title = data["title"]
        self.goal = data["goal"]
        self.is_showcase = bool(data.get("is_showcase"))
        path = data.get("path")
        self.path_link = f"{PATHS_PATH}/{path['path_id']}" if path else ""
        self.path_label = f"Rota: aşama {path['stage_index'] + 1}/{path['stage_count']}" if path else ""
        report = data["scope_report"] or {}
        self.course_covered = [CoveredTopic.model_validate(topic) for topic in report.get("covered", [])]
        self.course_missing = [MissingTopic.model_validate(topic) for topic in report.get("missing", [])]
        self.course_notes = report.get("notes", "")
        self.course_modules = [
            Module(module["title"], module["summary"], [
                LessonLink(
                    f"/kurs/{self.viewing_course}/ders/{lesson['id']}", lesson["title"],
                    "completed" if lesson["progress_status"] == "completed" else lesson["status"],
                ) for lesson in module["lessons"]
            ]) for module in data["modules"]
        ]
        self.course_deferred = deferred_topics(data)
        lessons = [lesson for module in self.course_modules for lesson in module.lessons]
        self.lesson_total = len(lessons)
        self.lesson_done = sum(lesson.status == "completed" for lesson in lessons)
        self.continue_href = next((lesson.href for lesson in lessons if lesson.status != "completed"), "")
        self.course_glossary = [
            GlossaryEntry(
                term=entry["term"], explanation=entry["explanation"],
                source_url=document_url(entry["source_url"]) or None,
            ) for entry in data["glossary"]
        ]
        self.view_status = "course"

    def _show_lesson(self, data: dict, *, feedback=None):
        """Öğrenciye açık blok ve deneme alanlarını çizime dönüştürür."""
        self.view_status = data["status"]
        self.view_title = data["title"]
        self.module_title = data["module_title"]
        self.objective = data["objective"]
        self.generation_line = data.get("generation_progress", "")
        self.chat_mode = data.get("chat_mode") or "normal"
        self.view_error = data.get("error") or ""
        self.completed = data["progress"] == "completed"
        self.previous_href, self.next_href = (
            f"/kurs/{self.viewing_course}/ders/{data[key]}" if data.get(key) else ""
            for key in ("previous_lesson_id", "next_lesson_id")
        )
        content = data["content"] or {}
        self.summary = content.get("summary", "")
        self.adaptation_note = (data.get("adaptation_note") or "").strip()
        previous = {block.index: block for block in self.blocks}
        blocks = []
        for index, block in enumerate(content.get("blocks", [])):
            attempts = data["attempts"].get(index, [])
            failed = {attempt["chosen_option"] for attempt in attempts if not attempt["is_correct"]}
            solved = any(attempt["is_correct"] for attempt in attempts)
            picked = {attempt["chosen_option"] for attempt in attempts if attempt["is_correct"]}
            attempt_no = attempts[-1]["attempt_no"] if attempts else 0
            old = previous.get(index)
            # Kod tahmini de burada gelir. Yalnız karar, geri bildirim ve açıklama alınır; rubrik ve yanılgı alınmaz.
            exercise = data["exercise"].get(index) or {}
            blocks.append(LessonBlock(
                index=index, kind=block["type"], markdown=block.get("markdown", ""),
                sources=[
                    PageLink(source["heading"] or source["url"], document_url(source["url"]))
                    for source in block["sources"]
                ],
                question=block.get("question", ""),
                options=[
                    Option(
                        option["text"], solved or option_index in failed,
                        "yanlis" if option_index in failed else ("dogru" if option_index in picked else ""),
                    )
                    for option_index, option in enumerate(block.get("options", []))
                ],
                attempt_no=attempt_no, solved=solved,
                feedback=feedback[1] if feedback and feedback[0] == index else (old.feedback if old else ""),
                code=block.get("code", ""), language=block.get("language") or "text",
                predict_prompt=block.get("predict_prompt", ""),
                revealed=exercise.get("explanation") or "",
                prompt=block.get("prompt", ""), submitted=bool(exercise.get("submitted")),
                evaluation=exercise.get("evaluation") or "none", verdict=exercise.get("verdict") or "",
                review=exercise.get("feedback") or "",
            ))
        self.blocks = blocks
        self.quizzes = sum(block.kind == "quiz" for block in blocks)
        self.solved = sum(block.solved for block in blocks)
        exercise = [block for block in blocks if block.kind == "exercise"]
        self.exercise_count = len(exercise)
        self.exercise_done = bool(exercise) and all(block.submitted for block in exercise)

    def _waiting(self) -> bool:
        """Ders yazılırken veya bir alıştırma ya da tahmin değerlendirilirken izlemenin sürmesi gerekir."""
        return self.view_status == "generating" or any(block.evaluation == "pending" for block in self.blocks)

    async def _poll_lesson(self, visit, course_id, lesson_id, identity):
        """Ders üretimini ve değerlendirmeyi yalnız aynı sayfa ve WebSocket açıkken izler."""
        from dokuders.web.app import app

        async with self:
            if self._poller == visit:
                return
            self._poller = visit
            revision = self._revision
            session = self.router.session
            path = self.router.url.path
        started, delay = time.monotonic(), 1.5
        try:
            while True:
                data = await asyncio.to_thread(call_service, identity, service.get_lesson, course_id, lesson_id)
                async with self:
                    if self._visit != visit or self.router.url.path != path:
                        return
                    if self._revision != revision:
                        revision = self._revision
                        continue
                    self._show_lesson(data)
                    load_chat = self.view_status == "ready" and self._chat_visit != visit
                    if load_chat:
                        self._chat_visit = visit
                    waiting = self._waiting()
                    if not waiting:
                        # Aynı kilitte bırakılır; hemen ardından gelen gönderim kendi izleyicisini başlatabilir.
                        self._poller = 0
                if load_chat:
                    await self._load_chat(visit, course_id, lesson_id, identity)
                if not waiting:
                    return
                if time.monotonic() - started > POLL_LIMIT:
                    async with self:
                        if self._visit == visit:
                            self.view_error = POLL_STOPPED
                    return
                await asyncio.sleep(delay)
                delay = min(delay * 1.5, 5.0)
                async with self:
                    namespace = app.event_namespace
                    if (self._visit != visit or self.router.url.path != path or namespace is None
                        or namespace.token_to_sid.get(session.client_token) != session.session_id):
                        return
        finally:
            async with self:
                if self._poller == visit:
                    self._poller = 0

    async def _load_chat(self, visit, course_id, lesson_id, identity):
        """Dersin sohbet geçmişini yükler; hata dersi değil yalnız sohbet panelini etkiler."""
        try:
            history = await asyncio.to_thread(
                call_service, identity, service.chat_history, course_id=course_id, lesson_id=lesson_id,
            )
        except Exception as error:
            async with self:
                if self._visit == visit:
                    self.chat_error = self._failed(error)
            return
        async with self:
            if self._visit == visit:
                self.chat = [chat_message(turn) for turn in history]

    @rx.event(background=True)
    async def watch_lesson(self, visit: int):
        """Gönderilen alıştırmanın veya tahminin değerlendirmesi bitene kadar dersi yeniler."""
        async with self:
            if visit != self._visit:
                return
            course_id, lesson_id, identity = self.viewing_course, self.viewing_lesson, self._identity()
        try:
            await self._poll_lesson(visit, course_id, lesson_id, identity)
        except Exception as error:
            async with self:
                if self._visit == visit:
                    self.view_error = self._failed(error)

    @rx.event(background=True)
    async def load_learning(self):
        """Dinamik sayfanın kurs veya ders kimliğini URL'den yükler."""
        async with self:
            parts = self.router.url.path.strip("/").split("/")
            lesson_page = len(parts) >= 4 and parts[-2] == "ders"
            ids = (parts[-3], parts[-1]) if lesson_page else (parts[-1], "0")
            self._visit += 1
            visit = self._visit
            self.view_status = "loading"
            self.view_title = ""
            self.view_error = ""
            self.blocks = []
            self.previous_href = self.next_href = ""
            self.working = False
            self.chat = []
            self.chat_pending = self.chat_error = self.chat_warning = ""
            self.chat_busy = False
            self.chat_mode = "normal"
            if any(not value.isascii() or not value.isdigit() or len(value) > 10 for value in ids):
                self.view_status = "error"
                self.view_error = "Kurs veya ders bulunamadı."
                return
            course_id, lesson_id = map(int, ids)
            self.viewing_course, self.viewing_lesson = course_id, lesson_id
            # Girişsizken servis 401 verirdi; sayfa onun yerine kilit kartını (giriş ve vitrin) gösterir.
            if not self._refresh_access():
                self.view_status = "locked"
                return
            identity = self._identity()
        try:
            if lesson_page:
                await self._poll_lesson(visit, course_id, lesson_id, identity)
            else:
                data = await asyncio.to_thread(call_service, identity, service.get_course, course_id)
                async with self:
                    if self._visit == visit:
                        self._show_course(data)
        except Exception as error:
            async with self:
                if self._visit == visit:
                    # Gösterilen ders geçici bir yenileme hatasıyla silinmez.
                    if self.view_status == "loading":
                        self.view_status = "error"
                    self.view_error = self._failed(error)

    @rx.event(background=True)
    async def set_showcase(self, flag: bool):
        """Açık kursu vitrine ekler ya da vitrinden çıkarır (`set_course_showcase`).

        Ekleme yalnız onay penceresinin eyleminden çağrılır; yön açıkça verilir ki eski bir
        sayfadaki "Vitrinden çıkar" tıklaması onaysız eklemeye dönüşmesin.

        Yalnız sahip girişliyken çalışır; arka uç da sahipliği ayrıca denetler. Vitrin salt
        okunurdur ve LLM çağırmaz; ziyaretçi yalnız yayımlanan kursları görür. Sonuç yalnız
        aynı ziyaret ve kimlik hâlâ geçerliyse yazılır; hata kurs sayfasında gösterilir.
        """
        async with self:
            if self.showcase_busy or self.access != "owner" or self.view_status != "course":
                return
            self.showcase_busy = True
            self.view_error = ""
            visit, course_id, flag = self._visit, self.viewing_course, bool(flag)
            identity = self._identity()
        try:
            await asyncio.to_thread(call_service, identity, service.showcase.set_course_showcase, course_id=course_id, flag=flag)
        except Exception as error:
            async with self:
                if self._visit == visit and identity["version"] == self._identity_version:
                    self.view_error = self._failed(error)
        else:
            async with self:
                if self._visit == visit and identity["version"] == self._identity_version:
                    self.is_showcase = flag
        finally:
            async with self:
                self.showcase_busy = False

    @rx.event(background=True)
    async def prepare_lesson(self, lesson_id: int):
        """Üretim işini başlatır ve sürerken ilerleme satırını yeniler."""
        async with self:
            if lesson_id != self.viewing_lesson or self.working or self.view_status not in {"planned", "failed"}:
                return
            self.working = True
            self.view_error = ""
            visit, course_id, lesson_id = self._visit, self.viewing_course, self.viewing_lesson
            identity = self._identity()
        try:
            await asyncio.to_thread(call_service, identity, service.start_generation, course_id, lesson_id)
            await self._poll_lesson(visit, course_id, lesson_id, identity)
        except Exception as error:
            async with self:
                if self._visit == visit:
                    self.view_error = self._failed(error)
        finally:
            async with self:
                if self._visit == visit:
                    self.working = False

    async def _respond(self, operation, lesson_id, index, **fields):
        """Cevabı state'e almadan servise yollar ve dönen gerekçeyi gösterir."""
        async with self:
            if lesson_id != self.viewing_lesson or self.working or self.view_status != "ready":
                return
            self.working = True
            self.view_error = ""
            visit, course_id, lesson_id = self._visit, self.viewing_course, self.viewing_lesson
            identity = self._identity()
        watch = False
        try:
            requests = {
                service.answer_quiz: service.QuizRequest,
                service.reveal_code: service.PredictionRequest,
                service.submit_exercise: service.ExerciseRequest,
            }
            request = requests[operation](block_index=index, **fields)
            result = await asyncio.to_thread(call_service, identity, operation, course_id, lesson_id, request)
            data = await asyncio.to_thread(call_service, identity, service.get_lesson, course_id, lesson_id)
            feedback = (index, result["explanation"]) if operation is service.answer_quiz else None
            async with self:
                if self._visit == visit:
                    self._revision += 1
                    self._show_lesson(data, feedback=feedback)
                    watch = self._waiting()
        except Exception as error:
            async with self:
                if self._visit == visit:
                    self.view_error = self._failed(error)
        finally:
            async with self:
                if self._visit == visit:
                    self.working = False
        return LearningState.watch_lesson(visit) if watch else None

    @rx.event(background=True)
    async def choose(self, lesson_id: int, index: int, chosen: int):
        """Seçilen quiz şıkkının değerlendirmesini ister."""
        return await self._respond(service.answer_quiz, lesson_id, index, chosen_option=chosen)

    @rx.event(background=True)
    async def predict(self, lesson_id: int, index: int, form: dict[str, str]):
        """Tahmini değerlendirme sırasına gönderir ve kod açıklamasını açar."""
        return await self._respond(service.reveal_code, lesson_id, index, prediction=form.get("prediction", ""))

    @rx.event(background=True)
    async def submit(self, lesson_id: int, index: int, form: dict[str, str]):
        """Alıştırma cevabını değerlendirme sırasına gönderir."""
        return await self._respond(service.submit_exercise, lesson_id, index, answer=form.get("answer", ""))

    @rx.event(background=True)
    async def retry_evaluation(self, lesson_id: int, index: int):
        """Başarısız değerlendirmeyi aynı cevapla yeniden başlatır ve izler."""
        async with self:
            if lesson_id != self.viewing_lesson or self.working or self.view_status != "ready":
                return
            self.working = True
            self.view_error = ""
            visit, course_id = self._visit, self.viewing_course
            identity = self._identity()
        try:
            await asyncio.to_thread(
                call_service, identity, service.retry_evaluation,
                course_id=course_id, lesson_id=lesson_id, block_index=index,
            )
        except Exception as error:
            async with self:
                if self._visit == visit:
                    self.view_error = self._failed(error)
            return None
        finally:
            async with self:
                self._revision += 1
                if self._visit == visit:
                    self.working = False
        return LearningState.watch_lesson(visit)

    @rx.event(background=True)
    async def send_chat(self, lesson_id: int, form: dict[str, str]):
        """Soruyu ders sohbetine gönderir; cevap gelince iki mesajı birlikte ekler."""
        async with self:
            if lesson_id != self.viewing_lesson or self.chat_busy or self.view_status != "ready":
                return
            self.chat_error = self.chat_warning = ""
            message = form.get("message", "")
            if not message.strip():
                self.chat_warning = "Önce sorunu yaz."
                return
            if len(message) > CHAT_LIMIT:
                self.chat_warning = f"Mesaj en fazla {CHAT_LIMIT} karakter olabilir."
                return
            self.chat_busy = True
            self.chat_pending = message
            visit, course_id = self._visit, self.viewing_course
            identity = self._identity()
        try:
            result = await asyncio.to_thread(
                call_service, identity, service.chat_send, course_id=course_id, lesson_id=lesson_id, message=message,
            )
            async with self:
                if self._visit == visit:
                    self.chat = [
                        *self.chat, ChatMessage("user", message),
                        chat_message({"role": "assistant", "content": result["answer"], "sources": result["sources"]}),
                    ]
                    self.chat_mode = result.get("mode") or self.chat_mode
        except Exception as error:
            async with self:
                if self._visit == visit:
                    self.chat_error = self._failed(error)
        finally:
            async with self:
                if self._visit == visit:
                    self.chat_busy = False
                    self.chat_pending = ""




STATUS_LABELS = (("generating", "Yazılıyor"), ("ready", "Hazır"), ("completed", "Tamamlandı"), ("failed", "Hata"))


def lesson_status_badge(status) -> rx.Component:
    """Ders durumunu Türkçe, renkli ve simgeli bir rozetle gösterir."""
    return rx.badge(
        rx.match(status, ("generating", rx.spinner(size="1")), ("completed", rx.icon("check", size=12)),
                 ("failed", rx.icon("circle-alert", size=12)), ("ready", rx.icon("circle-play", size=12)),
                 rx.icon("circle-dashed", size=12)),
        rx.match(status, *STATUS_LABELS, "Planlandı"),
        color_scheme=rx.match(status, ("ready", "indigo"), ("completed", "green"), ("failed", "red"),
                              ("generating", "amber"), "gray"),
        radius="full", variant="soft", flex_shrink="0",
    )


def lesson_link(lesson: rx.Var[LessonLink], index: rx.Var[int]) -> rx.Component:
    """Bir ders bağlantısı ve Türkçe durum rozeti çizer."""
    return rx.el.li(
        rx.link(
            rx.flex(
                rx.text(index + 1, size="1", weight="bold", color="var(--gray-11)", min_width="1.25rem"),
                rx.text(lesson.title, size="2", weight="medium", flex="1", color="var(--gray-12)"),
                lesson_status_badge(lesson.status),
                rx.icon("chevron-right", size=16, color="var(--gray-a8)", aria_hidden="true", flex_shrink="0"),
                align="center", spacing="3", padding="0.6rem 0.75rem", border_radius="var(--radius-3)",
                _hover={"background": "var(--accent-a2)"},
            ),
            href=lesson.href, underline="none", display="block",
        ),
    )


def course_module(module: rx.Var[Module], index: rx.Var[int]) -> rx.Component:
    """Modülün özetini ve sıralı derslerini gösterir."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.center(index + 1, class_name="dd-step-dot", background="var(--accent-a3)",
                          color="var(--accent-11)"),
                rx.flex(rx.heading(module.title, as_="h3", size="4"),
                        rx.text(module.summary, size="2", color_scheme="gray"), direction="column", spacing="1"),
                spacing="3",
            ),
            rx.el.ol(
                rx.foreach(module.lessons, lesson_link),
                style={"listStyle": "none", "margin": 0, "padding": 0, "display": "grid", "gap": "0.15rem"},
            ),
            direction="column", spacing="3",
        ),
        size="2",
    )


SHOWCASE_WARNING = ("Kursun başlığı, hedefi, müfredatı ve hazır dersleri herkese açık olur. Dersler senin için "
                    "uyarlanmış olabilir; kişisel ayrıntı içermediğinden emin ol.")


def showcase_button(state) -> rx.Component:
    """Vitrine ekleme onay penceresinden geçer; vitrinden çıkarma onaysızdır."""
    busy = {"size": "1", "variant": "soft", "color_scheme": "gray",
            "loading": state.showcase_busy, "disabled": state.showcase_busy}
    remove = rx.button(rx.icon("eye-off", size=14), "Vitrinden çıkar", on_click=state.set_showcase(False), **busy)
    add = rx.alert_dialog.root(
        rx.alert_dialog.trigger(rx.button(rx.icon("library", size=14), "Vitrine ekle", **busy)),
        rx.alert_dialog.content(
            rx.alert_dialog.title("Kurs vitrine eklensin mi?"),
            rx.alert_dialog.description(SHOWCASE_WARNING, size="2"),
            rx.flex(
                rx.alert_dialog.cancel(rx.button("Vazgeç", variant="soft", color_scheme="gray")),
                rx.alert_dialog.action(rx.button("Vitrine ekle", on_click=state.set_showcase(True))),
                spacing="3", justify="end", margin_top="1rem",
            ),
            max_width="26rem",
        ),
    )
    return rx.cond(state.is_showcase, remove, add)


def course_page() -> rx.Component:
    """Kursun hedefini, kapsam özetini, modüllerini ve sözlüğünü açar."""
    state = LearningState
    return page_container(
        access_bar(),
        rx.cond(state.view_error != "", alert(state.view_error)),
        rx.cond(state.view_status == "loading", rx.card(skeleton_lines(4), size="3")),
        rx.cond(state.view_status == "locked", access_gate()),
        rx.cond(state.view_status == "course", rx.flex(
            rx.card(
                rx.flex(
                    rx.flex(
                        rx.badge(rx.icon("graduation-cap", size=12), "Kurs", radius="full"),
                        rx.badge(state.course_modules.length(), " modül · ", state.lesson_total, " ders",
                                 radius="full", color_scheme="gray"),
                        rx.cond(state.path_link != "", rx.link(
                            rx.badge(rx.icon("route", size=12), state.path_label, radius="full", variant="outline"),
                            href=state.path_link, underline="none",
                        )),
                        rx.cond(state.is_showcase, rx.badge(rx.icon("library", size=12), "Vitrinde", radius="full",
                                                            color_scheme="green")),
                        rx.spacer(),
                        rx.cond(state.access == "owner", rx.fragment(
                            showcase_button(state), delete_course_button(state.viewing_course, state.view_title),
                        )),
                        spacing="2", wrap="wrap", align="center",
                    ),
                    rx.heading(state.view_title, as_="h1", size=rx.breakpoints(initial="7", md="8"),
                               letter_spacing="-0.02em"),
                    rx.flex(
                        rx.icon("target", size=16, color="var(--accent-11)", aria_hidden="true", flex_shrink="0",
                                margin_top="0.2rem"),
                        rx.text(state.goal, size="3", color_scheme="gray"),
                        spacing="2",
                    ),
                    rx.flex(
                        rx.flex(
                            rx.text("İlerleme", size="1", color_scheme="gray"),
                            rx.text(state.lesson_done, "/", state.lesson_total, " ders tamamlandı", size="1",
                                    weight="medium"),
                            justify="between",
                        ),
                        rx.progress(
                            value=rx.cond(state.lesson_total > 0, state.lesson_done * 100 / state.lesson_total, 0),
                            aria_label="Kurs ilerlemesi",
                        ),
                        direction="column", spacing="2",
                    ),
                    rx.cond(state.continue_href != "", link_button(
                        rx.cond(state.lesson_done > 0, "Kaldığın yerden devam et", "İlk derse başla"),
                        state.continue_href, trailing="arrow-right", size="3", width="fit-content",
                    )),
                    direction="column", spacing="4",
                ),
                size="4",
            ),
            section_title("Müfredat", "list-tree"),
            rx.foreach(state.course_modules, course_module),
            deferred_section(state.course_deferred),
            rx.cond(
                (state.course_covered.length() > 0) | (state.course_missing.length() > 0) | (state.course_notes != ""),
                coverage_report(state.course_covered, state.course_missing, state.course_notes),
            ),
            glossary_table(state.course_glossary),
            direction="column", spacing="5",
        )),
        width="56rem",
    )


def block_header(icon: str, label: str) -> rx.Component:
    """Ders bloğunun türünü küçük bir başlıkla belirtir."""
    return rx.flex(
        rx.icon(icon, size=14, aria_hidden="true"),
        rx.text(label, size="2", weight="bold"),
        spacing="2", align="center", color="var(--accent-11)",
    )


def source_link(source: rx.Var[PageLink]) -> rx.Component:
    """Görünür kaynak başlığını güvenli bir belge bağlantısıyla açar."""
    return rx.cond(source.url != "", chip(source.title, icon="book-open", href=source.url))


def explanation_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Anlatımı okunaklı markdown ve kaynak etiketleriyle çizer."""
    return rx.flex(
        block_header("book-open-text", "Anlatım"),
        rx.box(safe_markdown(block.markdown), class_name="dd-prose"),
        rx.cond(block.sources.length() > 0, rx.flex(
            rx.text("Kaynak", size="1", color_scheme="gray"),
            rx.foreach(block.sources, source_link),
            spacing="2", wrap="wrap", align="center", padding_top="0.75rem", border_top="1px solid var(--gray-a4)",
        )),
        direction="column", spacing="3",
    )


def quiz_option(block: rx.Var[LessonBlock], option: rx.Var[Option], index: rx.Var[int], choose=None,
                busy=None) -> rx.Component:
    """Quiz şıkkını seçilebilir kart olarak, denenmişse doğru veya yanlış haliyle çizer.

    `choose` şık indeksinden tıklama olayını üretir, `busy` şıkları kilitleyen koşuldur.
    Verilmezse öğrencinin kendi dersindeki kalıcı deneme (`LearningState.choose`) kullanılır;
    vitrin kendi kaydetmeyen olayını verir.
    """
    if choose is None:
        def choose(chosen):
            """Öğrencinin kendi dersinde seçilen şıkkı kalıcı deneme olarak gönderir."""
            return LearningState.choose(LearningState.viewing_lesson, block.index, chosen)
    busy = LearningState.working if busy is None else busy
    return rx.button(
        rx.match(
            option.mark,
            ("dogru", rx.icon("circle-check", size=18, aria_hidden="true", flex_shrink="0")),
            ("yanlis", rx.icon("circle-x", size=18, aria_hidden="true", flex_shrink="0")),
            rx.icon("circle", size=18, aria_hidden="true", flex_shrink="0"),
        ),
        rx.text(inline_code(option.text), as_="span", flex="1", size="3"),
        rx.match(option.mark, ("dogru", rx.text("Doğru", size="1", weight="bold")),
                 ("yanlis", rx.text("Yanlış", size="1", weight="bold")), rx.fragment()),
        variant="surface", color_scheme="gray", size="3", class_name="dd-option", data_mark=option.mark,
        disabled=option.disabled | busy, on_click=choose(index),
    )


def quiz_block(block: rx.Var[LessonBlock], choose=None, busy=None) -> rx.Component:
    """Quiz şıklarını, deneme sayısını ve seçilen şıkkın gerekçesini çizer.

    `choose` ve `busy` olduğu gibi `quiz_option`'a geçer; vitrin aynı görünümü kullanır.
    """
    return rx.flex(
        rx.flex(
            block_header("circle-help", "Quiz"),
            rx.cond(block.attempt_no > 0, rx.badge("Deneme ", block.attempt_no, radius="full", color_scheme="gray")),
            justify="between", align="center",
        ),
        rx.heading(inline_code(block.question), as_="h3", size="4", line_height="1.4"),
        rx.flex(
            rx.foreach(block.options, lambda option, index: quiz_option(block, option, index, choose, busy)),
            direction="column", spacing="2",
        ),
        rx.cond(block.attempt_no > 0, rx.callout.root(
            rx.callout.icon(rx.icon(rx.cond(block.solved, "party-popper", "lightbulb"), size=16)),
            rx.flex(
                rx.text(rx.cond(block.solved, "Doğru", "Yanlış"), weight="bold", role="status"),
                rx.cond(block.feedback != "", rx.text(inline_code(block.feedback), size="2")),
                direction="column", spacing="1",
            ),
            color_scheme=rx.cond(block.solved, "green", "amber"), variant="surface",
        )),
        direction="column", spacing="3",
    )


def code_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Kodu ve tahmin formunu gösterir; tahmin gönderilince önce sonucunu, sonra açıklamayı açar."""
    return rx.flex(
        block_header("code-xml", "Kod"),
        rx.box(
            rx.flex(
                rx.badge(block.language, variant="soft", color_scheme="gray", radius="full"),
                rx.flex(rx.icon("ban", size=12, aria_hidden="true"), rx.text("Kod çalıştırılmaz.", size="1"),
                        spacing="1", align="center", color="var(--gray-11)"),
                justify="between", align="center", padding="0.4rem 0.75rem", background="var(--gray-a2)",
                border_bottom="1px solid var(--gray-a5)",
            ),
            rx.code_block(
                block.code, language=block.language, can_copy=True,
                copy_button=rx.icon_button(
                    rx.icon("copy", size=14), aria_label="Kodu kopyala", type="button", variant="soft",
                    color_scheme="gray", size="1", on_click=rx.set_clipboard(block.code),
                    position="absolute", top="0.5rem", right="0.5rem",
                ),
            ),
            class_name="dd-code",
        ),
        rx.text(inline_code(block.predict_prompt), weight="medium"),
        rx.cond(
            block.submitted,
            rx.flex(
                evaluation_slot(block),
                rx.callout.root(
                    rx.callout.icon(rx.icon("lightbulb", size=16)),
                    rx.box(safe_markdown(block.revealed), class_name="dd-prose", font_size="var(--font-size-2)"),
                    color_scheme="indigo", variant="surface",
                ),
                direction="column", spacing="3",
            ),
            rx.form(rx.flex(
                rx.el.label(rx.text("Tahminin", size="2", weight="medium"),
                            html_for=f"prediction-{block.index}"),
                rx.flex(
                    rx.input(id=f"prediction-{block.index}", name="prediction", placeholder="Bu kod ne yapar?",
                             required=True, size="3", flex="1", min_width="12rem"),
                    rx.button(rx.icon("eye", size=14), "Açıklamayı göster", type="submit", size="3",
                              disabled=LearningState.working),
                    spacing="2", wrap="wrap",
                ),
                direction="column", spacing="2",
            ), on_submit=lambda form: LearningState.predict(LearningState.viewing_lesson, block.index, form)),
        ),
        direction="column", spacing="3",
    )


VERDICTS = {"correct": ("Doğru", "green"), "partial": ("Kısmen", "amber"), "incorrect": ("Yanlış", "red")}


def evaluation_slot(block: rx.Var[LessonBlock]) -> rx.Component:
    """Gönderilen alıştırmanın veya tahminin değerlendirme durumunu, kararını ve geri bildirimini gösterir."""
    return rx.match(
        block.evaluation,
        ("pending", rx.callout.root(
            rx.callout.icon(rx.spinner(size="2")),
            rx.callout.text("Değerlendiriliyor…"),
            color_scheme="gray", variant="surface", role="status",
        )),
        ("done", rx.card(
            rx.flex(
                rx.flex(
                    rx.text("Değerlendirme", size="2", weight="bold"),
                    rx.badge(
                        rx.match(block.verdict, *[(key, label) for key, (label, _) in VERDICTS.items()], "Sonuç"),
                        color_scheme=rx.match(block.verdict, *[(key, tone) for key, (_, tone) in VERDICTS.items()],
                                              "gray"),
                        radius="full", size="2",
                    ),
                    spacing="2", align="center",
                ),
                rx.box(safe_markdown(block.review), class_name="dd-prose", font_size="var(--font-size-2)"),
                direction="column", spacing="3",
            ),
            size="2", role="status",
            border_left=rx.match(block.verdict, *[(key, f"3px solid var(--{tone}-9)") for key, (_, tone) in
                                                   VERDICTS.items()], "3px solid var(--gray-8)"),
        )),
        ("failed", rx.callout.root(
            rx.callout.icon(rx.icon("circle-alert", size=16)),
            rx.flex(
                rx.text("Değerlendirme tamamlanamadı. Cevabın kayıtlı, yeniden deneyebilirsin.", size="2"),
                rx.button(
                    rx.icon("rotate-ccw", size=14), "Yeniden değerlendir", size="2", variant="soft",
                    color_scheme="red", width="fit-content", disabled=LearningState.working,
                    on_click=LearningState.retry_evaluation(LearningState.viewing_lesson, block.index),
                ),
                direction="column", spacing="2",
            ),
            color_scheme="red", variant="surface", role="alert",
        )),
        rx.fragment(),
    )


def exercise_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Alıştırmayı ve kayıt durumuna göre cevap formunu gösterir."""
    return rx.flex(
        block_header("pencil-line", "Alıştırma"),
        rx.box(safe_markdown(block.prompt), class_name="dd-prose"),
        rx.cond(
            block.submitted,
            rx.flex(alert(_SUBMITTED, tone="green", icon="circle-check", role="status"), evaluation_slot(block),
                    direction="column", spacing="3"),
            rx.form(rx.flex(
                rx.el.label(rx.text("Cevabın", size="2", weight="medium"), html_for=f"answer-{block.index}"),
                rx.text_area(id=f"answer-{block.index}", name="answer", placeholder="Cevabını buraya yaz",
                             required=True, rows="6", size="3"),
                rx.button(rx.icon("send", size=14), "Gönder", type="submit", size="3", width="fit-content",
                          disabled=LearningState.working),
                direction="column", spacing="2",
            ), on_submit=lambda form: LearningState.submit(LearningState.viewing_lesson, block.index, form)),
        ),
        direction="column", spacing="3",
    )


def lesson_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Dersin bir bloğunu türüne göre kart içinde çizer."""
    return rx.card(
        rx.match(
            block.kind,
            ("explanation", explanation_block(block)),
            ("quiz", quiz_block(block)), ("code", code_block(block)), ("exercise", exercise_block(block)),
            rx.fragment(),
        ),
        key=f"{LearningState.viewing_lesson}-{block.index}",
        size="3",
    )


def lesson_progress() -> rx.Component:
    """Quiz ve alıştırma ilerlemesini kısa rozetlerle gösterir."""
    state = LearningState
    return rx.flex(
        rx.cond(state.quizzes > 0, rx.badge(rx.icon("circle-help", size=12), "Quiz ", state.solved, "/", state.quizzes,
                                            radius="full", color_scheme="indigo")),
        rx.cond(state.exercise_count > 0, rx.badge(
            rx.icon(rx.cond(state.exercise_done, "circle-check", "pencil-line"), size=12),
            rx.cond(state.exercise_done, "Alıştırma gönderildi", "Alıştırma bekliyor"),
            radius="full", color_scheme=rx.cond(state.exercise_done, "green", "amber"),
        )),
        rx.cond(state.completed, rx.badge(rx.icon("check", size=12), "Tamamlandı", radius="full",
                                          color_scheme="green")),
        spacing="2", wrap="wrap", align="center",
    )


def lesson_header() -> rx.Component:
    """Kaydırırken üstte kalan ders başlığı: modül, başlık ve ilerleme."""
    state = LearningState
    return rx.box(
        rx.flex(
            rx.flex(
                rx.cond(state.viewing_course > 0, rx.link(
                    rx.flex(rx.icon("arrow-left", size=14, aria_hidden="true"), "Kursa dön", spacing="1", align="center"),
                    href=f"/kurs/{state.viewing_course}", size="1",
                )),
                rx.cond(state.module_title != "", rx.text("·", size="1", color_scheme="gray")),
                rx.text(state.module_title, size="1", color_scheme="gray", truncate=True),
                spacing="2", align="center", min_width="0",
            ),
            rx.flex(
                rx.heading(state.view_title, as_="h1", size=rx.breakpoints(initial="5", md="6"),
                           letter_spacing="-0.01em"),
                rx.cond(state.view_status == "ready", lesson_progress()),
                justify="between", align="center", spacing="3", wrap="wrap",
            ),
            direction="column", spacing="1", class_name="dd-wrap", padding_y=rx.breakpoints(initial="0.75rem", md="1rem"),
        ),
        class_name="dd-sticky", border_bottom="1px solid var(--gray-a4)",
    )


def chat_bubble(message: rx.Var[ChatMessage]) -> rx.Component:
    """Öğrenci mesajını sağda, asistan cevabını kaynaklarıyla solda çizer."""
    user = message.role == "user"
    return rx.flex(
        rx.box(
            rx.el.span(rx.cond(user, "Sen: ", "Asistan: "), class_name="dd-sr"),
            rx.cond(
                user,
                rx.text(message.content, size="2", white_space="pre-wrap"),
                rx.box(safe_markdown(message.content), class_name="dd-prose"),
            ),
            rx.cond(message.sources.length() > 0, rx.flex(
                rx.foreach(message.sources, source_link), spacing="1", wrap="wrap", margin_top="0.5rem",
            )),
            padding="0.6rem 0.8rem", max_width="92%", min_width="0",
            border_radius=rx.cond(user, "var(--radius-4) var(--radius-4) var(--radius-1) var(--radius-4)",
                                  "var(--radius-4) var(--radius-4) var(--radius-4) var(--radius-1)"),
            background=rx.cond(user, "var(--accent-a4)", "var(--gray-a3)"),
        ),
        justify=rx.cond(user, "end", "start"),
    )


def chat_panel() -> rx.Component:
    """Dersin kaynaklarına dayanan sohbet: mesajlar, ipucu modu ve gönderme formu."""
    state = LearningState
    return rx.card(
        rx.flex(
            rx.flex(
                rx.icon("messages-square", size=16, color="var(--accent-11)", aria_hidden="true"),
                rx.heading("Ders sohbeti", as_="h2", size="3"),
                spacing="2", align="center",
            ),
            rx.cond(state.chat_mode == "ipucu", rx.callout.root(
                rx.callout.icon(rx.icon("lightbulb", size=14)),
                rx.callout.text("İpucu modu: alıştırma açıkken cevabı vermem, yol gösteririm.", size="1"),
                color_scheme="amber", size="1", variant="surface",
            )),
            # Ters yönlü kaydırma kutusu hep en altta başlar; yeni cevap kendiliğinden görünür.
            rx.flex(
                rx.flex(
                    rx.cond(
                        (state.chat.length() == 0) & (state.chat_pending == ""),
                        rx.text("Bu dersle ilgili sorunu yaz. Cevaplar dersin kaynaklarına dayanır.", size="2",
                                color_scheme="gray"),
                    ),
                    rx.foreach(state.chat, chat_bubble),
                    rx.cond(state.chat_pending != "", rx.flex(
                        rx.flex(
                            rx.box(rx.text(state.chat_pending, size="2", white_space="pre-wrap"),
                                   padding="0.6rem 0.8rem", max_width="92%", background="var(--accent-a4)",
                                   border_radius="var(--radius-4)", opacity="0.75"),
                            justify="end",
                        ),
                        busy_line("Cevap hazırlanıyor…"),
                        direction="column", spacing="2",
                    )),
                    direction="column", spacing="3",
                ),
                direction="column-reverse", class_name="dd-chat", role="log", aria_live="polite",
                aria_label="Sohbet geçmişi",
                # Sabit panelin kalanı yaklaşık 32rem; "Gönder" 720 piksellik ekranda da görünür kalır.
                max_height=rx.breakpoints(initial="min(28rem, 55dvh)", lg="clamp(10rem, 100dvh - 32rem, 28rem)"),
                overflow_y="auto", padding_right="0.25rem",
            ),
            rx.cond(state.chat_warning != "", alert(state.chat_warning, tone="amber", icon="triangle-alert")),
            rx.cond(state.chat_error != "", alert(state.chat_error)),
            rx.form(
                rx.flex(
                    rx.el.label(rx.text("Sorun", size="1", weight="medium", color_scheme="gray"),
                                html_for="chat-message"),
                    rx.text_area(id="chat-message", name="message", max_length=CHAT_LIMIT, rows="2",
                                 placeholder="Örneğin: Bu kavram neden gerekli?", disabled=state.chat_busy),
                    rx.button(rx.icon("send", size=14), "Gönder", type="submit", size="2", width="100%",
                              loading=state.chat_busy, disabled=state.chat_busy),
                    direction="column", spacing="2",
                ),
                key=f"{state.viewing_lesson}-{state.chat.length()}",
                on_submit=lambda form: LearningState.send_chat(LearningState.viewing_lesson, form),
            ),
            direction="column", spacing="3",
        ),
        size="2", role="complementary", aria_label="Ders sohbeti",
    )


def completion_banner() -> rx.Component:
    """Ders bitince kutlar; sonraki derse `lesson_nav` geçirir, son dersten kursa dönülür."""
    state = LearningState
    return rx.cond(state.completed, rx.callout.root(
        rx.callout.icon(rx.icon("trophy", size=18)),
        rx.flex(
            rx.text("Ders tamamlandı", weight="bold", size="3"),
            rx.cond(state.next_href == "", link_button(
                "Kursa dön", f"/kurs/{state.viewing_course}", variant="soft", color_scheme="green", width="fit-content",
            )),
            direction="column", spacing="2",
        ),
        color_scheme="green", variant="surface", size="3", role="status",
    ))


def lesson_nav() -> rx.Component:
    """Önceki ve sonraki derse geçirir; bağlantılar yalnız ders yüklüyken dolu olduğu için başka durumda çizilmez."""
    state = LearningState
    return rx.cond((state.previous_href != "") | (state.next_href != ""), rx.el.nav(
        rx.flex(
            rx.cond(state.previous_href != "", link_button(
                "Önceki ders", state.previous_href, icon="arrow-left", variant="soft", color_scheme="gray", size="3",
            )),
            rx.cond(state.next_href != "", link_button(
                "Sonraki ders", state.next_href, trailing="arrow-right", size="3", margin_left="auto",
                variant=rx.cond(state.completed, "solid", "soft"),
            )),
            spacing="3", wrap="wrap",
        ),
        aria_label="Dersler arası geçiş",
    ))


def adaptation_box() -> rx.Component:
    """Ders yazarının uyarlama notunu ilk bloğun üstünde gösterir.

    Not ders yazarının kanıta dayanan 1-2 cümlesidir ve iki durumdan birini anlatır: ders bu
    öğrencinin önceki cevaplarına göre değişti (neyin, hangi kanıt yüzünden), ya da veri vardı
    ama bu derse dokunmadığı için ders planlandığı gibi kaldı. Başlık bu yüzden tarafsızdır;
    "uyarlandı" demek ikinci durumda notla çelişirdi. Model çıktısı olduğu için ham HTML
    kapalı markdown ile çizilir. Bağlantı, öğrencinin kanıtı ve düzeltmeyi gördüğü panele gider.
    """
    return rx.callout.root(
        rx.callout.icon(rx.icon("user-round-check", size=18)),
        rx.flex(
            rx.text("Bu ders için uyarlama notu", weight="bold", size="2"),
            rx.box(safe_markdown(LearningState.adaptation_note), class_name="dd-prose",
                   font_size="var(--font-size-2)"),
            rx.link("Seni nasıl tanıdığımı gör", href=PROFILE_PATH, size="1", weight="medium"),
            direction="column", spacing="1",
        ),
        color_scheme="indigo", variant="surface", size="2", role="note", aria_label="Uyarlama notu",
    )


def lesson_body() -> rx.Component:
    """Ders durumuna göre üretim, hazırlık veya ders içeriğini seçer."""
    state = LearningState
    return rx.match(
        state.view_status,
        ("loading", rx.card(skeleton_lines(5), size="3")),
        ("locked", access_gate()),
        ("generating", rx.card(
            rx.flex(
                busy_line(rx.cond(state.generation_line != "", state.generation_line, "Ders yazılıyor")),
                skeleton_lines(4),
                direction="column", spacing="4",
            ),
            size="3",
        )),
        ("planned", "failed", empty_state(
            rx.cond(state.view_status == "failed", "circle-alert", "file-pen-line"),
            rx.cond(state.view_status == "failed", "Ders hazırlanamadı", "Bu ders henüz yazılmadı"),
            rx.cond(state.view_status == "failed", "Yeniden deneyebilirsin.",
                    "Hazırladığında dokümandan kaynaklı anlatım, quiz ve alıştırmalar oluşturulur."),
            rx.button(rx.icon("sparkles", size=16), "Dersi hazırla", size="3",
                      on_click=state.prepare_lesson(state.viewing_lesson), disabled=state.working,
                      loading=state.working),
        )),
        ("ready", rx.flex(
            rx.cond(state.objective != "", rx.flex(
                rx.icon("target", size=16, color="var(--accent-11)", aria_hidden="true", flex_shrink="0",
                        margin_top="0.25rem"),
                rx.text(inline_code(state.objective), size="3", color_scheme="gray"),
                spacing="2",
            )),
            rx.cond(state.summary != "", rx.callout.root(
                rx.callout.icon(rx.icon("list", size=16)),
                rx.callout.text(inline_code(state.summary)),
                variant="soft", color_scheme="gray",
            )),
            rx.cond(state.adaptation_note != "", adaptation_box()),
            rx.foreach(state.blocks, lesson_block),
            completion_banner(),
            direction="column", spacing="4", width="100%",
        )),
        rx.fragment(),
    )


def lesson_page() -> rx.Component:
    """Üretim durumunu ya da etkileşimli ders içeriğini ve ilerlemeyi gösterir."""
    state = LearningState
    return rx.box(
        rx.cond(state.view_title != "", lesson_header()),
        rx.grid(
            rx.flex(
                access_bar(),
                rx.cond(state.view_error != "", alert(state.view_error)),
                rx.cond(
                    (state.view_error != "") & (state.view_status != "loading"),
                    rx.button(rx.icon("refresh-cw", size=14), "Durumu yeniden oku", variant="soft",
                              width="fit-content", on_click=state.load_learning),
                ),
                rx.cond((state.view_title == "") & (state.viewing_course > 0), rx.link(
                    rx.flex(rx.icon("arrow-left", size=14), "Kursa dön", spacing="1", align="center"),
                    href=f"/kurs/{state.viewing_course}", size="2",
                )),
                lesson_body(),
                lesson_nav(),
                direction="column", spacing="4", min_width="0",
            ),
            rx.box(
                rx.cond(state.view_status == "ready", chat_panel()),
                position=rx.breakpoints(initial="static", lg="sticky"), top="11rem", align_self="start",
            ),
            columns=rx.breakpoints(initial="1", lg="minmax(0, 44rem) 20rem"), spacing="6", justify="center",
            class_name="dd-wrap",
            padding_top=rx.breakpoints(initial="1.25rem", md="2rem"), padding_bottom=rx.breakpoints(initial="3rem", md="4rem"),
        ),
    )
