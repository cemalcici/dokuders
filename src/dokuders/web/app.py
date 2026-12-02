"""Ana sayfa, durum ve kurs sayfalarını FastAPI rotalarıyla aynı Reflex uygulamasında sunar."""

import reflex as rx
from reflex.config import get_config

from dokuders.api.main import create_api
from dokuders.web import courses, home, learning, profile, status
from dokuders.web.ui import HOME_PATH, PROFILE_PATH, STATUS_PATH, layout


def index() -> rx.Component:
    """Ortak yerleşim içinde ana sayfayı açar."""
    return layout(home.page())


def status_page() -> rx.Component:
    """Ortak yerleşim içinde servis durumunu açar."""
    return layout(status.page())


def new_course() -> rx.Component:
    """Ortak yerleşim içinde yeni kurs sayfasını açar."""
    return layout(courses.page())


def profile_page() -> rx.Component:
    """Ortak yerleşim içinde öğrenci profilini açar."""
    return layout(profile.page())


def course() -> rx.Component:
    """Ortak yerleşim içinde kurs sayfasını açar."""
    return layout(learning.course_page())


def lesson() -> rx.Component:
    """Ortak yerleşim içinde ders sayfasını açar."""
    return layout(learning.lesson_page())


DESCRIPTION = "Resmî dokümantasyonu grilling, kapsam raporu, onay, ders ve quizlerle kişisel bir kursa çevirir."

# Reflex 0.11 FastAPI dönüştürücüsünün lifespan'ını kendisi çalıştırır.
app = rx.App(
    api_transformer=create_api(get_config().prepend_backend_path("/").rstrip("/")),
    html_lang="tr",
)
app.add_page(index, route=HOME_PATH, title="dokuders · Dokümandan kişisel kurs", description=DESCRIPTION)
app.add_page(status_page, route=STATUS_PATH, title="Durum · dokuders", on_load=status.StatusState.load)
app.add_page(new_course, route=courses.COURSE_PATH, title="Yeni kurs · dokuders", on_load=courses.CourseState.load(True))
app.add_page(course, route=learning.COURSE_ROUTE, title="Kurs · dokuders", on_load=learning.LearningState.load_learning)
app.add_page(lesson, route=learning.LESSON_ROUTE, title="Ders · dokuders", on_load=learning.LearningState.load_learning)
app.add_page(profile_page, route=PROFILE_PATH, title="Seni nasıl tanıyorum · dokuders", on_load=profile.ProfileState.load_profile)
