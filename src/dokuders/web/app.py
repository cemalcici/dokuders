"""Durum ve kurs sayfalarını FastAPI rotalarıyla aynı Reflex uygulamasında sunar."""

import reflex as rx
from reflex.config import get_config

from dokuders.api.main import create_api
from dokuders.web import courses, learning, status


def layout(content: rx.Component) -> rx.Component:
    """Sayfayı ortak gezinme çubuğu ve okunabilir içerik genişliğiyle yerleştirir."""
    return rx.box(
        rx.box(
            rx.container(
                rx.flex(
                    rx.text("dokuders", weight="bold", size="5"),
                    rx.flex(
                        rx.link("Durum", href="/"),
                        rx.link("Yeni kurs", href=courses.COURSE_PATH),
                        spacing="5",
                    ),
                    justify="between", align="center", spacing="4", wrap="wrap", as_="div",
                ),
                size="3",
            ),
            as_="nav", aria_label="Ana gezinme", border_bottom="1px solid var(--gray-6)",
            background="var(--color-panel-solid)", padding="1rem",
        ),
        rx.container(
            rx.box(content, as_="main", max_width="48rem", margin="0 auto"),
            size="3", padding="2.5rem 1rem 4rem",
        ),
        min_height="100vh", background="var(--gray-2)",
    )


def home() -> rx.Component:
    """Ortak yerleşim içinde servis durumunu açar."""
    return layout(status.page())


def new_course() -> rx.Component:
    """Ortak yerleşim içinde yeni kurs sayfasını açar."""
    return layout(courses.page())


def course() -> rx.Component:
    """Ortak yerleşim içinde kurs sayfasını açar."""
    return layout(learning.course_page())


def lesson() -> rx.Component:
    """Ortak yerleşim içinde ders sayfasını açar."""
    return layout(learning.lesson_page())


# Reflex 0.11 FastAPI dönüştürücüsünün lifespan'ını kendisi çalıştırır.
app = rx.App(
    api_transformer=create_api(get_config().prepend_backend_path("/").rstrip("/")),
)
app.add_page(home, route="/", title="Durum · dokuders", on_load=status.StatusState.load)
app.add_page(new_course, route=courses.COURSE_PATH, title="Yeni kurs · dokuders", on_load=courses.CourseState.load(True))
app.add_page(course, route=learning.COURSE_ROUTE, title="Kurs · dokuders", on_load=learning.LearningState.load_learning)
app.add_page(lesson, route=learning.LESSON_ROUTE, title="Ders · dokuders", on_load=learning.LearningState.load_learning)
