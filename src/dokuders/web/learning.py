"""Kurs ağacını ve cevap anahtarı taşımayan ders bloklarını gösterir."""

import asyncio
from dataclasses import dataclass, field

import reflex as rx

from dokuders.api import lessons as service
from dokuders.lessons.schemas import CoveredTopic, GlossaryEntry, MissingTopic
from dokuders.web.courses import CourseState, call_service, error_message
from dokuders.web.curriculum import PageLink, covered_topic, document_url, glossary_table, missing_topic

COURSE_ROUTE = "/kurs/[course_id]"
LESSON_ROUTE = "/kurs/[course_id]/ders/[lesson_id]"
_SUBMITTED = "Cevabın kaydedildi; değerlendirme yakında (F10)"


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


class LearningState(CourseState):
    """Kurs görüşmesinin kimliğini kullanır, açık dersin öğrenci görünümünü tutar."""

    _visit: int = 0
    viewing_course: int = 0
    viewing_lesson: int = 0
    view_status: str = ""
    view_error: str = ""
    working: bool = False
    view_title: str = ""
    goal: str = ""
    course_modules: list[Module] = []
    course_glossary: list[GlossaryEntry] = []
    course_covered: list[CoveredTopic] = []
    course_missing: list[MissingTopic] = []
    course_notes: str = ""
    module_title: str = ""
    objective: str = ""
    summary: str = ""
    blocks: list[LessonBlock] = []
    quizzes: int = 0
    solved: int = 0
    exercise_count: int = 0
    exercise_done: bool = False
    completed: bool = False
    next_href: str = ""
    generation_line: str = ""

    def _show_course(self, data: dict):
        """Kurs başlığını, kapsamı, modülleri ve sözlüğü ekrana hazırlar."""
        self.view_title = data["title"]
        self.goal = data["goal"]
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
        self.course_glossary = [
            GlossaryEntry(
                term=entry["term"], explanation=entry["explanation"],
                source_url=document_url(entry["source_url"]) or None,
            ) for entry in data["glossary"]
        ]
        self.view_status = "course"

    def _show_lesson(self, data: dict, *, feedback=None, reveal=None):
        """Öğrenciye açık blok ve deneme alanlarını çizime dönüştürür."""
        self.view_status = data["status"]
        self.view_title = data["title"]
        self.module_title = data["module_title"]
        self.objective = data["objective"]
        self.generation_line = data.get("generation_progress", "")
        self.view_error = data.get("error") or ""
        self.completed = data["progress"] == "completed"
        next_id = data.get("next_lesson_id")
        self.next_href = f"/kurs/{self.viewing_course}/ders/{next_id}" if next_id else ""
        content = data["content"] or {}
        self.summary = content.get("summary", "")
        previous = {block.index: block for block in self.blocks}
        blocks = []
        for index, block in enumerate(content.get("blocks", [])):
            attempts = data["attempts"].get(index, [])
            failed = {attempt["chosen_option"] for attempt in attempts if not attempt["is_correct"]}
            solved = any(attempt["is_correct"] for attempt in attempts)
            attempt_no = attempts[-1]["attempt_no"] if attempts else 0
            old = previous.get(index)
            blocks.append(LessonBlock(
                index=index, kind=block["type"], markdown=block.get("markdown", ""),
                sources=[
                    PageLink(source["heading"] or source["url"], document_url(source["url"]))
                    for source in block["sources"]
                ],
                question=block.get("question", ""),
                options=[
                    Option(option["text"], solved or option_index in failed)
                    for option_index, option in enumerate(block.get("options", []))
                ],
                attempt_no=attempt_no, solved=solved,
                feedback=feedback[1] if feedback and feedback[0] == index else (old.feedback if old else ""),
                code=block.get("code", ""), language=block.get("language") or "text",
                predict_prompt=block.get("predict_prompt", ""),
                revealed=reveal[1] if reveal and reveal[0] == index else (old.revealed if old else ""),
                prompt=block.get("prompt", ""), submitted=data["exercise"].get(index, False),
            ))
        self.blocks = blocks
        self.quizzes = sum(block.kind == "quiz" for block in blocks)
        self.solved = sum(block.solved for block in blocks)
        exercise = [block for block in blocks if block.kind == "exercise"]
        self.exercise_count = len(exercise)
        self.exercise_done = bool(exercise) and all(block.submitted for block in exercise)

    async def _poll_lesson(self, visit, course_id, lesson_id, identity):
        """Ders üretimini yalnız aynı sayfa ve WebSocket açıkken izler."""
        from dokuders.web.app import app

        async with self:
            session = self.router.session
            path = self.router.url.path
        while True:
            data = await asyncio.to_thread(call_service, identity, service.get_lesson, course_id, lesson_id)
            async with self:
                if self._visit != visit or self.router.url.path != path:
                    return
                self._show_lesson(data)
                if self.view_status != "generating":
                    return
            await asyncio.sleep(1.5)
            async with self:
                namespace = app.event_namespace
                if (self._visit != visit or self.router.url.path != path or namespace is None
                    or namespace.token_to_sid.get(session.client_token) != session.session_id):
                    return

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
            self.next_href = ""
            self.working = False
            if any(not value.isascii() or not value.isdigit() or len(value) > 10 for value in ids):
                self.view_status = "error"
                self.view_error = "Kurs veya ders bulunamadı."
                return
            course_id, lesson_id = map(int, ids)
            self.viewing_course, self.viewing_lesson = course_id, lesson_id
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
                    self.view_status = "error"
                    self.view_error = error_message(error)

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
                    self.view_error = error_message(error)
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
            reveal = (index, result["explanation"]) if operation is service.reveal_code else None
            async with self:
                if self._visit == visit:
                    self._show_lesson(data, feedback=feedback, reveal=reveal)
        except Exception as error:
            async with self:
                if self._visit == visit:
                    self.view_error = error_message(error)
        finally:
            async with self:
                if self._visit == visit:
                    self.working = False

    @rx.event(background=True)
    async def choose(self, lesson_id: int, index: int, chosen: int):
        """Seçilen quiz şıkkının değerlendirmesini ister."""
        await self._respond(service.answer_quiz, lesson_id, index, chosen_option=chosen)

    @rx.event(background=True)
    async def predict(self, lesson_id: int, index: int, form: dict[str, str]):
        """Tahmini göndererek kod açıklamasını açar."""
        await self._respond(service.reveal_code, lesson_id, index, prediction=form.get("prediction", ""))

    @rx.event(background=True)
    async def submit(self, lesson_id: int, index: int, form: dict[str, str]):
        """Alıştırma cevabını değerlendirme sırasına gönderir."""
        await self._respond(service.submit_exercise, lesson_id, index, answer=form.get("answer", ""))


def lesson_link(lesson: rx.Var[LessonLink]) -> rx.Component:
    """Bir ders bağlantısı ve Türkçe durum rozeti çizer."""
    return rx.hstack(
        rx.link(lesson.title, href=lesson.href),
        rx.badge(
            rx.match(
                lesson.status, ("generating", "Yazılıyor"), ("ready", "Hazır"),
                ("completed", "Tamamlandı"), ("failed", "Hata"), "Planlandı",
            ),
            color_scheme=rx.match(lesson.status, ("ready", "green"), ("completed", "green"), ("failed", "red"), "gray"),
        ),
        align="center", spacing="3",
    )


def course_module(module: rx.Var[Module]) -> rx.Component:
    """Modülün özetini ve sıralı derslerini gösterir."""
    return rx.card(rx.vstack(
        rx.heading(module.title, size="4"), rx.text(module.summary),
        rx.foreach(module.lessons, lesson_link), align="stretch", spacing="3",
    ))


def course_page() -> rx.Component:
    """Kursun hedefini, kapsam özetini, modüllerini ve sözlüğünü açar."""
    state = LearningState
    return rx.vstack(
        rx.cond(state.view_error != "", rx.callout(state.view_error, color_scheme="red", role="alert")),
        rx.cond(state.view_status == "loading", rx.spinner()),
        rx.cond(state.view_status == "course", rx.vstack(
            rx.heading(state.view_title, size="7"), rx.text(state.goal),
            rx.cond(
                (state.course_covered.length() > 0) | (state.course_missing.length() > 0) | (state.course_notes != ""),
                rx.card(rx.vstack(
                    rx.heading("Kapsam", size="4"),
                    rx.foreach(state.course_covered, covered_topic),
                    rx.foreach(state.course_missing, missing_topic),
                    rx.cond(state.course_notes != "", rx.text(state.course_notes)),
                    align="stretch", spacing="3",
                )),
            ),
            rx.foreach(state.course_modules, course_module),
            glossary_table(state.course_glossary),
            align="stretch", spacing="4",
        )),
        align="stretch", width="100%",
    )


def source_link(source: rx.Var[PageLink]) -> rx.Component:
    """Görünür kaynak başlığını güvenli bir belge bağlantısıyla açar."""
    return rx.cond(source.url != "", rx.link("Kaynak: ", source.title, href=source.url, is_external=True, size="1"))


def quiz_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Quiz şıklarını, deneme sayısını ve seçilen şıkkın gerekçesini çizer."""
    return rx.vstack(
        rx.heading(block.question, size="4"),
        rx.foreach(block.options, lambda option, index: rx.button(
            option.text, variant="soft", disabled=option.disabled | LearningState.working,
            on_click=LearningState.choose(LearningState.viewing_lesson, block.index, index), width="100%", white_space="normal", height="auto",
        )),
        rx.cond(block.attempt_no > 0, rx.vstack(
            rx.text("Deneme ", block.attempt_no, size="2"),
            rx.text(rx.cond(block.solved, "Doğru", "Yanlış"), weight="bold", role="status"),
            rx.cond(block.feedback != "", rx.text(block.feedback)),
            spacing="1", align="start",
        )),
        width="100%", align="stretch",
    )


def code_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Kodu ve tahmin formunu gösterir, yanıt gelince açıklamayı açar."""
    return rx.vstack(
        rx.code_block(block.code, language=block.language),
        rx.text("Kod çalıştırılmaz.", size="1", color_scheme="gray"),
        rx.text(block.predict_prompt),
        rx.cond(
            block.revealed != "", rx.markdown(block.revealed),
            rx.form(rx.vstack(
                rx.input(name="prediction", placeholder="Tahminin", aria_label="Tahminin", required=True),
                rx.button("Açıklamayı göster", type="submit", disabled=LearningState.working), align="stretch",
            ), on_submit=lambda form: LearningState.predict(LearningState.viewing_lesson, block.index, form)),
        ),
        align="stretch",
    )


def exercise_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Alıştırmayı ve kayıt durumuna göre cevap formunu gösterir."""
    return rx.vstack(
        rx.markdown(block.prompt),
        rx.cond(
            block.submitted, rx.text(_SUBMITTED, role="status"),
            rx.form(rx.vstack(
                rx.text_area(name="answer", placeholder="Cevabın", aria_label="Alıştırma cevabın", required=True),
                rx.button("Gönder", type="submit", disabled=LearningState.working), align="stretch",
            ), on_submit=lambda form: LearningState.submit(LearningState.viewing_lesson, block.index, form)),
        ),
        align="stretch",
    )


def lesson_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Dersin bir bloğunu türüne göre kart içinde çizer."""
    return rx.card(
        rx.match(
            block.kind,
            ("explanation", rx.vstack(rx.markdown(block.markdown), rx.foreach(block.sources, source_link), align="stretch")),
            ("quiz", quiz_block(block)), ("code", code_block(block)), ("exercise", exercise_block(block)),
            rx.fragment(),
        ),
        key=f"{LearningState.viewing_lesson}-{block.index}",
    )


def lesson_page() -> rx.Component:
    """Üretim durumunu ya da etkileşimli ders içeriğini ve ilerlemeyi gösterir."""
    state = LearningState
    return rx.vstack(
        rx.cond(state.viewing_course > 0, rx.link("Kursa dön", href=f"/kurs/{state.viewing_course}", size="2")),
        rx.cond(state.view_title != "", rx.vstack(
            rx.text(state.module_title, size="2", color_scheme="gray"),
            rx.heading(state.view_title, size="7"),
            rx.text(state.objective), align="stretch", spacing="1",
        )),
        rx.cond(state.view_error != "", rx.callout(state.view_error, color_scheme="red", role="alert")),
        rx.cond(
            (state.view_error != "") & ((state.view_status == "generating") | (state.view_status == "error")),
            rx.button("Durumu yeniden oku", variant="soft", on_click=state.load_learning),
        ),
        rx.match(
            state.view_status,
            ("loading", rx.spinner()),
            ("generating", rx.hstack(
                rx.spinner(), rx.text(rx.cond(state.generation_line != "", state.generation_line, "Ders yazılıyor")),
                role="status",
            )),
            ("planned", "failed", rx.button(
                "Dersi hazırla", on_click=state.prepare_lesson(state.viewing_lesson), disabled=state.working,
            )),
            ("ready", rx.vstack(
                rx.hstack(
                    rx.text("Quizler ", state.solved, "/", state.quizzes, size="2"),
                    rx.cond(state.exercise_count > 0, rx.text(
                        rx.cond(state.exercise_done, "Alıştırma gönderildi", "Alıştırma bekliyor"), size="2",
                    )),
                    spacing="4",
                ),
                rx.cond(state.completed, rx.hstack(
                    rx.callout("Ders tamamlandı", color_scheme="green", role="status"),
                    rx.cond(state.next_href != "", rx.link("Sonraki ders", href=state.next_href)), wrap="wrap",
                )),
                rx.cond(state.summary != "", rx.text(state.summary)),
                rx.foreach(state.blocks, lesson_block),
                align="stretch", width="100%", spacing="4",
            )),
            rx.fragment(),
        ),
        width="100%", align="stretch", spacing="4",
    )
