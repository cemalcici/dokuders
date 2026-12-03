"""Sahibin vitrine koyduğu kursları kimliksiz, salt okunur gösterir.

Veri yalnız `dokuders.api.showcase` servisinden gelir. Bu servis cevap anahtarını,
seçenek gerekçelerini, öğrenci ilerlemesini ve uyarlama notunu zaten vermez. Vitrin
LLM çağırmaz ve hiçbir şey kaydetmez. Quiz şıkları tıklanabilir: tıklanan şık
`check_showcase_quiz` ile denetlenir; doğru şıkkın indeksi hiç gelmez, yalnız seçilen
şıkkın doğru olup olmadığı ve açıklaması döner. Sonuç yalnız o sekmenin State'inde
durur, yeni ders yüklemesi siler; aynı soruda yeniden denemek serbesttir. Kimlik
okunmaz, böylece vitrin her ortamda aynı görünür. Kendi kursunu oluşturmak isteyen
kişi kendi kurulumunu yapmaya yönlendirilir.
"""

import asyncio
from dataclasses import dataclass, field, replace

import reflex as rx

from dokuders.api import showcase as service
from dokuders.lessons.schemas import GlossaryEntry
from dokuders.web.courses import error_message
from dokuders.web.curriculum import (
    DeferredTopic,
    PageLink,
    deferred_section,
    deferred_topics,
    document_url,
    glossary_table,
)
from dokuders.web.learning import (
    LessonBlock,
    Option,
    block_header,
    explanation_block,
    quiz_block,
)
from dokuders.web.ui import (
    HOME_PATH,
    SHOWCASE_PATH,
    alert,
    empty_state,
    link_button,
    page_container,
    page_header,
    safe_markdown,
    section_title,
    skeleton_lines,
)

COURSE_ROUTE = f"{SHOWCASE_PATH}/[course_id]"
LESSON_ROUTE = f"{SHOWCASE_PATH}/[course_id]/ders/[lesson_id]"
# Kurulum anlatımı şimdilik depodaki README'de; F18'de doküman sitesi bağlantısı gelecek.
INSTALL_NOTE = "Kurulum: README"
RATE_LIMITED = "Çok hızlı deniyorsun. Biraz bekleyip yeniden dene."


@dataclass
class ShowcaseLesson:
    """Vitrin ağacındaki bir dersin bağlantısını taşır."""

    href: str
    title: str


@dataclass
class ShowcaseModule:
    """Vitrin kursunun modül başlığını ve ders bağlantılarını taşır."""

    title: str
    lessons: list[ShowcaseLesson] = field(default_factory=list)


@dataclass
class ShowcaseCourse:
    """Vitrin listesindeki kurs kartının alanlarını taşır."""

    href: str
    title: str
    goal: str
    modules: int
    lessons: int


def _valid_id(value: str) -> bool:
    """URL parçasının servis sınırına sığan pozitif bir tam sayı olduğunu denetler."""
    return value.isascii() and value.isdigit() and len(value) <= 18 and int(value) > 0


def public_blocks(content: dict) -> list[LessonBlock]:
    """Cevapsız ders görünümünü çizim bloklarına çevirir; quiz şıkları denenebilir başlar."""
    return [
        LessonBlock(
            index=index, kind=block["type"], markdown=block.get("markdown", ""),
            sources=[PageLink(source.get("heading") or source["url"], document_url(source["url"]))
                     for source in block.get("sources", [])],
            question=block.get("question", ""),
            options=[Option(option["text"], False) for option in block.get("options", [])],
            code=block.get("code", ""), language=block.get("language") or "text",
            predict_prompt=block.get("predict_prompt", ""), prompt=block.get("prompt", ""),
        )
        for index, block in enumerate(content.get("blocks", []))
    ]


class ShowcaseState(rx.State):
    """Vitrin listesini, açık kursun ağacını ve okunan dersi tutar."""

    _visit: int = 0
    _lesson_id: int = 0
    status: str = "loading"
    error: str = ""
    courses: list[ShowcaseCourse] = []
    course_id: int = 0
    title: str = ""
    goal: str = ""
    modules: list[ShowcaseModule] = []
    deferred: list[DeferredTopic] = []
    glossary: list[GlossaryEntry] = []
    lesson_total: int = 0
    first_href: str = ""
    lesson_title: str = ""
    module_title: str = ""
    lesson_position: str = ""
    summary: str = ""
    blocks: list[LessonBlock] = []
    prev_href: str = ""
    next_href: str = ""
    # Quiz denetimi başarısız olduysa hangi blokta olduğu ve Türkçe uyarısı; kalıcı değildir.
    quiz_error_block: int = -1
    quiz_error: str = ""

    def _show_course(self, data: dict):
        """Kursun hedefini, modül ağacını ve sözlüğünü ekrana hazırlar."""
        base = f"{SHOWCASE_PATH}/{data['id']}"
        self.course_id = data["id"]
        self.title = data["title"] or "Adsız kurs"
        self.goal = data["goal"]
        self.modules = [
            ShowcaseModule(module["title"], [
                ShowcaseLesson(f"{base}/ders/{lesson['id']}", lesson["title"]) for lesson in module["lessons"]
            ]) for module in data["modules"]
        ]
        self.deferred = deferred_topics(data)
        lessons = [lesson for module in self.modules for lesson in module.lessons]
        self.lesson_total = len(lessons)
        self.first_href = lessons[0].href if lessons else ""
        self.glossary = [
            GlossaryEntry(term=entry["term"], explanation=entry["explanation"],
                          source_url=document_url(entry["source_url"]) or None)
            for entry in data.get("glossary") or []
        ]

    def _start(self) -> int:
        """Yeni sayfa yüklemesi için sayaç alır ve önceki içeriği temizler."""
        self._visit += 1
        self.status = "loading"
        self.error = self.quiz_error = ""
        self.quiz_error_block = -1
        return self._visit

    @rx.event(background=True)
    async def load_list(self):
        """Vitrindeki kursları listeler."""
        async with self:
            visit = self._start()
        try:
            rows = await asyncio.to_thread(service.list_showcase_courses)
            async with self:
                if visit == self._visit:
                    self.courses = [
                        ShowcaseCourse(f"{SHOWCASE_PATH}/{row['id']}", row["title"] or "Adsız kurs", row["goal"],
                                       len(row["modules"]), sum(len(module["lessons"]) for module in row["modules"]))
                        for row in rows
                    ]
                    self.status = "ready"
        except Exception as error:
            async with self:
                if visit == self._visit:
                    self.status, self.error = "error", error_message(error)

    @rx.event(background=True)
    async def load_page(self):
        """URL'deki vitrin kursunu ve varsa dersini yükler, dersin ağaçtaki yerini bulur."""
        async with self:
            visit = self._start()
            parts = self.router.url.path.strip("/").split("/")
            lesson_page = len(parts) >= 4 and parts[-2] == "ders"
            ids = (parts[-3], parts[-1]) if lesson_page else (parts[-1], "1")
            if not all(map(_valid_id, ids)):
                self.status = "missing"
                return
            course_id, lesson_id = map(int, ids)
            if course_id != self.course_id:
                self.modules, self.title = [], ""
        try:
            course = await asyncio.to_thread(service.get_showcase_curriculum, course_id)
            content = None
            if lesson_page:
                content = await asyncio.to_thread(service.get_showcase_lesson, course_id, lesson_id)
        except Exception as error:
            async with self:
                if visit == self._visit:
                    missing = getattr(error, "status_code", None) == 404
                    self.status, self.error = ("missing", "") if missing else ("error", error_message(error))
            return
        async with self:
            if visit != self._visit:
                return
            self._show_course(course)
            if content is not None:
                href = f"{SHOWCASE_PATH}/{course_id}/ders/{lesson_id}"
                order = [(module.title, lesson) for module in self.modules for lesson in module.lessons]
                position = next((index for index, (_, lesson) in enumerate(order) if lesson.href == href), -1)
                self.module_title = order[position][0] if position >= 0 else ""
                self.lesson_position = f"Ders {position + 1}/{len(order)}" if position >= 0 else ""
                self.prev_href = order[position - 1][1].href if position > 0 else ""
                self.next_href = order[position + 1][1].href if 0 <= position < len(order) - 1 else ""
                self._lesson_id = lesson_id
                self.lesson_title = content.get("title") or (order[position][1].title if position >= 0 else "")
                self.summary = content.get("summary", "")
                self.blocks = public_blocks(content)
            self.status = "ready"

    @rx.event
    async def check_quiz(self, index: int, chosen: int):
        """Vitrin quizinde tıklanan şıkkı denetler ve sonucu yalnız bu sekmede gösterir.

        `check_showcase_quiz` kimliksizdir, hiçbir şey kaydetmez ve doğru şıkkın indeksini
        vermez. Dönen doğru/yanlış bilgisi seçilen şıkka işaret olarak, açıklama da bloğun
        geri bildirimi olarak yazılır; aynı soruda başka şık denemek serbesttir. Hız sınırı
        (429) ve diğer hatalar bloğun altında Türkçe uyarı olarak görünür.

        Args:
            index: Dersteki blok sırası.
            chosen: Seçilen şıkkın sırası.
        """
        blocks = self.get_value("blocks")
        if self.status != "ready" or not 0 <= index < len(blocks) or blocks[index].kind != "quiz" \
                or not 0 <= chosen < len(blocks[index].options):
            return
        course_id, lesson_id, visit = self.course_id, self._lesson_id, self._visit
        try:
            result = await asyncio.to_thread(service.check_showcase_quiz, course_id, lesson_id, index, chosen)
        except Exception as error:
            if visit == self._visit:
                limited = getattr(error, "status_code", None) == 429
                self.quiz_error_block, self.quiz_error = index, RATE_LIMITED if limited else error_message(error)
            return
        if visit != self._visit:
            return
        self.quiz_error_block, self.quiz_error = -1, ""
        block, correct = blocks[index], bool(result["is_correct"])
        options = [replace(option, mark="dogru" if correct else "yanlis") if number == chosen else option
                   for number, option in enumerate(block.options)]
        updated = replace(block, options=options, attempt_no=block.attempt_no + 1, solved=correct,
                          feedback=result.get("explanation") or "")
        self.blocks = [updated if number == index else item for number, item in enumerate(blocks)]


def try_note(text: str) -> rx.Component:
    """Etkileşimli bloğun altında, denemek için kendi kursunu açmaya çağırır."""
    return rx.flex(
        rx.icon("lock-keyhole", size=14, color="var(--gray-a10)", aria_hidden="true", flex_shrink="0"),
        rx.text(text, " ", rx.link("Kendi kurulumunu yap", href=HOME_PATH, weight="medium"), size="2",
                color_scheme="gray"),
        spacing="2", align="center", padding="0.6rem 0.8rem", border_radius="var(--radius-3)",
        background="var(--gray-a2)", border="1px dashed var(--gray-a6)",
    )


def quiz_preview(block: rx.Var[LessonBlock]) -> rx.Component:
    """Quizi dersteki görünümle çizer; tıklama kaydetmeyen vitrin denetimine gider."""
    state = ShowcaseState
    return rx.flex(
        quiz_block(block, choose=lambda chosen: state.check_quiz(block.index, chosen), busy=False),
        rx.cond(state.quiz_error_block == block.index, alert(state.quiz_error, tone="amber", icon="triangle-alert")),
        rx.text("Vitrinde cevapların kaydedilmez.", size="1", color_scheme="gray"),
        direction="column", spacing="3",
    )


def code_preview(block: rx.Var[LessonBlock]) -> rx.Component:
    """Örnek kodu ve tahmin sorusunu açıklamasız gösterir."""
    return rx.flex(
        block_header("code-xml", "Kod", "blue"),
        rx.box(
            rx.flex(
                rx.badge(block.language, variant="soft", color_scheme="gray", radius="full"),
                rx.flex(rx.icon("ban", size=12, aria_hidden="true"), rx.text("Kod çalıştırılmaz.", size="1"),
                        spacing="1", align="center", color="var(--gray-11)"),
                justify="between", align="center", padding="0.4rem 0.75rem", background="var(--gray-a2)",
                border_bottom="1px solid var(--gray-a5)",
            ),
            rx.code_block(block.code, language=block.language),
            class_name="dd-code",
        ),
        rx.text(block.predict_prompt, weight="medium"),
        try_note("Tahminini yazıp açıklamayı görmek için:"),
        direction="column", spacing="3",
    )


def exercise_preview(block: rx.Var[LessonBlock]) -> rx.Component:
    """Alıştırma metnini cevap formu olmadan gösterir."""
    return rx.flex(
        block_header("pencil-line", "Alıştırma", "orange"),
        rx.box(safe_markdown(block.prompt), class_name="dd-prose"),
        try_note("Cevabını yazıp değerlendirme almak için:"),
        direction="column", spacing="3",
    )


def showcase_block(block: rx.Var[LessonBlock]) -> rx.Component:
    """Ders bloğunu türüne göre salt okunur kartta çizer."""
    return rx.card(
        rx.match(
            block.kind,
            ("explanation", explanation_block(block)),
            ("quiz", quiz_preview(block)), ("code", code_preview(block)), ("exercise", exercise_preview(block)),
            rx.fragment(),
        ),
        key=f"{ShowcaseState.lesson_title}-{block.index}",
        size="3", as_="section",
    )


def readonly_badge() -> rx.Component:
    """Görünümün salt okunur olduğunu belirten rozet."""
    return rx.badge(rx.icon("eye", size=12), "Salt okunur", radius="full", color_scheme="gray", variant="soft")


def own_course_card() -> rx.Component:
    """Vitrin sayfalarının sonunda kendi kursunu oluşturma çağrısı."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.heading("Kendi kursunu oluşturmak için kendi kurulumunu yap", as_="h2", size="4"),
                rx.text("dokuders'i Docker ile kendi bilgisayarına ya da sunucuna kurarsın, kendi sahip şifrenle "
                        "girersin. Kurslar, cevaplar ve alıştırmalar orada senindir. ", INSTALL_NOTE,
                        size="2", color_scheme="gray"),
                direction="column", spacing="1", flex="1", min_width="16rem",
            ),
            link_button("Nasıl kurulur", HOME_PATH, icon="server", size="3", variant="soft"),
            justify="between", align="center", spacing="4", wrap="wrap",
        ),
        size="3", class_name="dd-hero",
    )


def missing_state() -> rx.Component:
    """Vitrinde olmayan ya da henüz yazılmamış ders için yönlendirme."""
    return empty_state(
        "book-x", "Bu sayfa vitrinde yok",
        "Kurs vitrinden kaldırılmış ya da bu ders henüz yazılmamış olabilir.",
        link_button("Örnek kurslara dön", SHOWCASE_PATH, icon="library", variant="soft"),
    )


def course_card(course: rx.Var[ShowcaseCourse]) -> rx.Component:
    """Vitrin listesinde bir kursu hedefi ve boyutuyla gösterir."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.badge(rx.icon("graduation-cap", size=12), "Örnek kurs", radius="full"),
                rx.badge(course.modules, " modül · ", course.lessons, " ders", radius="full", color_scheme="gray"),
                spacing="2", wrap="wrap",
            ),
            rx.heading(course.title, as_="h2", size="6", letter_spacing="-0.01em"),
            rx.flex(
                rx.icon("target", size=16, color="var(--accent-11)", aria_hidden="true", flex_shrink="0",
                        margin_top="0.2rem"),
                rx.text(course.goal, size="2", color_scheme="gray"),
                spacing="2",
            ),
            link_button("Kursu gez", course.href, trailing="arrow-right", width="fit-content"),
            direction="column", spacing="3",
        ),
        size="3", class_name="dd-lift",
    )


def list_page() -> rx.Component:
    """Vitrindeki kursları kartlarla listeler."""
    state = ShowcaseState
    return page_container(
        page_header(
            "Örnek kurslar",
            "Dokümandan hazırlanmış gerçek bir kursu, derslerini ve sözlüğünü giriş yapmadan oku.",
            "Vitrin", "library",
        ),
        rx.match(
            state.status,
            ("loading", rx.card(skeleton_lines(3), size="3")),
            ("error", alert(state.error)),
            rx.cond(
                state.courses.length() > 0,
                rx.flex(rx.foreach(state.courses, course_card), direction="column", spacing="4"),
                empty_state("library", "Vitrin şimdilik boş", "Sahip henüz bir kursu vitrine eklemedi."),
            ),
        ),
        own_course_card(),
        width="52rem",
    )


def lesson_row(lesson: rx.Var[ShowcaseLesson], index: rx.Var[int]) -> rx.Component:
    """Modüldeki bir dersin numaralı bağlantısı."""
    return rx.el.li(
        rx.link(
            rx.flex(
                rx.text(index + 1, size="1", weight="bold", color="var(--gray-11)", min_width="1.25rem"),
                rx.text(lesson.title, size="2", weight="medium", flex="1", color="var(--gray-12)"),
                rx.icon("chevron-right", size=16, color="var(--gray-a8)", aria_hidden="true", flex_shrink="0"),
                align="center", spacing="3", padding="0.6rem 0.75rem", border_radius="var(--radius-3)",
                _hover={"background": "var(--accent-a2)"},
            ),
            href=lesson.href, underline="none", display="block",
        ),
    )


def module_card(module: rx.Var[ShowcaseModule], index: rx.Var[int]) -> rx.Component:
    """Modül başlığını ve sıralı ders bağlantılarını gösterir."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.center(index + 1, class_name="dd-step-dot", background="var(--accent-a3)",
                          color="var(--accent-11)"),
                rx.heading(module.title, as_="h3", size="4"),
                spacing="3", align="center",
            ),
            rx.el.ol(
                rx.foreach(module.lessons, lesson_row),
                style={"listStyle": "none", "margin": 0, "padding": 0, "display": "grid", "gap": "0.15rem"},
            ),
            direction="column", spacing="3",
        ),
        size="2",
    )


def course_page() -> rx.Component:
    """Vitrin kursunun hedefini, modüllerini ve sözlüğünü gösterir."""
    state = ShowcaseState
    return page_container(
        rx.link(rx.flex(rx.icon("arrow-left", size=14, aria_hidden="true"), "Örnek kurslar", spacing="1",
                        align="center"), href=SHOWCASE_PATH, size="2", width="fit-content"),
        rx.match(
            state.status,
            ("loading", rx.card(skeleton_lines(4), size="3")),
            ("missing", missing_state()),
            ("error", alert(state.error)),
            rx.flex(
                rx.card(
                    rx.flex(
                        rx.flex(
                            rx.badge(rx.icon("graduation-cap", size=12), "Örnek kurs", radius="full"),
                            rx.badge(state.modules.length(), " modül · ", state.lesson_total, " ders",
                                     radius="full", color_scheme="gray"),
                            readonly_badge(),
                            spacing="2", wrap="wrap",
                        ),
                        rx.heading(state.title, as_="h1", size=rx.breakpoints(initial="7", md="8"),
                                   letter_spacing="-0.02em"),
                        rx.flex(
                            rx.icon("target", size=16, color="var(--accent-11)", aria_hidden="true", flex_shrink="0",
                                    margin_top="0.2rem"),
                            rx.text(state.goal, size="3", color_scheme="gray"),
                            spacing="2",
                        ),
                        rx.text("Sahibin kendisi için hazırladığı kurs. Dersleri okuyup quizleri deneyebilirsin; "
                                "hiçbir şey kaydedilmez, sahibin cevapları ve ilerlemesi gösterilmez.",
                                size="2", color_scheme="gray"),
                        rx.cond(state.first_href != "", link_button(
                            "İlk dersi oku", state.first_href, trailing="arrow-right", size="3", width="fit-content",
                        )),
                        direction="column", spacing="4",
                    ),
                    size="4", class_name="dd-hero",
                ),
                section_title("Müfredat", "list-tree"),
                rx.foreach(state.modules, module_card),
                deferred_section(state.deferred),
                glossary_table(state.glossary),
                own_course_card(),
                direction="column", spacing="5",
            ),
        ),
        width="56rem",
    )


def lesson_page() -> rx.Component:
    """Vitrin dersini anlatım, kod, quiz ve alıştırma metniyle salt okunur gösterir."""
    state = ShowcaseState
    course_href = f"{SHOWCASE_PATH}/{state.course_id}"
    return rx.box(
        rx.cond(state.status == "ready", rx.box(
            rx.flex(
                rx.flex(
                    rx.link(rx.flex(rx.icon("arrow-left", size=14, aria_hidden="true"), "Kursa dön", spacing="1",
                                    align="center"), href=course_href, size="1"),
                    rx.cond(state.module_title != "", rx.text("·", size="1", color_scheme="gray")),
                    rx.text(state.module_title, size="1", color_scheme="gray", truncate=True),
                    spacing="2", align="center", min_width="0",
                ),
                rx.flex(
                    rx.heading(state.lesson_title, as_="h1", size=rx.breakpoints(initial="5", md="6"),
                               letter_spacing="-0.01em"),
                    rx.flex(
                        rx.cond(state.lesson_position != "", rx.badge(state.lesson_position, radius="full",
                                                                      color_scheme="gray")),
                        readonly_badge(),
                        spacing="2", align="center",
                    ),
                    justify="between", align="center", spacing="3", wrap="wrap",
                ),
                direction="column", spacing="1", class_name="dd-wrap",
                padding_y=rx.breakpoints(initial="0.75rem", md="1rem"), max_width="48rem",
            ),
            class_name="dd-sticky", border_bottom="1px solid var(--gray-a4)",
        )),
        page_container(
            rx.match(
                state.status,
                ("loading", rx.card(skeleton_lines(5), size="3")),
                ("missing", missing_state()),
                ("error", alert(state.error)),
                rx.flex(
                    rx.cond(state.summary != "", rx.callout.root(
                        rx.callout.icon(rx.icon("list", size=16)),
                        rx.callout.text(state.summary),
                        variant="soft", color_scheme="gray",
                    )),
                    rx.foreach(state.blocks, showcase_block),
                    rx.flex(
                        rx.cond(state.prev_href != "", link_button("Önceki ders", state.prev_href, icon="arrow-left",
                                                                   variant="soft")),
                        rx.spacer(),
                        rx.cond(state.next_href != "",
                                link_button("Sonraki ders", state.next_href, trailing="arrow-right"),
                                link_button("Kursa dön", course_href, variant="soft")),
                        align="center", spacing="3", wrap="wrap",
                    ),
                    own_course_card(),
                    direction="column", spacing="4",
                ),
            ),
            width="48rem",
        ),
    )

