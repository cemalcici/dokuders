"""Ana sayfa, durum ve kurs sayfalarını FastAPI rotalarıyla aynı Reflex uygulamasında sunar."""

import reflex as rx
from reflex.config import get_config

from dokuders.api.main import create_api
from dokuders.web import courses, home, learning, paths, profile, showcase, status
from dokuders.web.ui import (
    COURSES_PATH,
    HOME_PATH,
    OWNER_PATH,
    PATHS_PATH,
    PROFILE_PATH,
    SHOWCASE_PATH,
    STATUS_PATH,
    backend_error,
    layout,
)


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


def path_detail() -> rx.Component:
    """Ortak yerleşim içinde öğrenme rotası sayfasını açar."""
    return layout(paths.path_page())


def course_list() -> rx.Component:
    """Ortak yerleşim içinde kurslarım listesini açar."""
    return layout(courses.courses_page())


def path_list() -> rx.Component:
    """Ortak yerleşim içinde rotalarım listesini açar."""
    return layout(paths.list_page())


def showcase_list() -> rx.Component:
    """Ortak yerleşim içinde vitrin listesini açar."""
    return layout(showcase.list_page())


def showcase_course() -> rx.Component:
    """Ortak yerleşim içinde vitrin kursunu açar."""
    return layout(showcase.course_page())


def showcase_lesson() -> rx.Component:
    """Ortak yerleşim içinde vitrin dersini açar."""
    return layout(showcase.lesson_page())


def owner() -> rx.Component:
    """Ortak yerleşim içinde kurulumun giriş sayfasını açar."""
    return layout(courses.owner_page())


def with_access(*events):
    """Sayfa açılışına erişim denetimini ekler; üst çubuk "" iken menü çizmediği için her sayfa bunu tetikler."""
    return [courses.CourseState.check_access, *events]


DESCRIPTION = "Resmî dokümantasyonu grilling, kapsam raporu, onay, ders ve quizlerle kişisel bir kursa çevirir."

# Reflex 0.11 FastAPI dönüştürücüsünün lifespan'ını kendisi çalıştırır.
app = rx.App(
    api_transformer=create_api(get_config().prepend_backend_path("/").rstrip("/")),
    html_lang="tr",
    backend_exception_handler=backend_error,
)
app.add_page(index, route=HOME_PATH, title="dokuders · Dokümandan kişisel kurs", description=DESCRIPTION,
             on_load=courses.CourseState.open_home)
app.add_page(status_page, route=STATUS_PATH, title="Durum · dokuders", on_load=with_access(status.StatusState.load))
app.add_page(new_course, route=courses.COURSE_PATH, title="Yeni kurs · dokuders", on_load=with_access(courses.CourseState.load(True)))
app.add_page(course, route=learning.COURSE_ROUTE, title="Kurs · dokuders", on_load=with_access(learning.LearningState.load_learning))
app.add_page(lesson, route=learning.LESSON_ROUTE, title="Ders · dokuders", on_load=with_access(learning.LearningState.load_learning))
app.add_page(path_detail, route=paths.PATH_ROUTE, title="Öğrenme rotası · dokuders", on_load=with_access(paths.PathState.load_path))
app.add_page(course_list, route=COURSES_PATH, title="Kurslarım · dokuders", on_load=courses.CourseState.load_courses)
app.add_page(path_list, route=PATHS_PATH, title="Rotalarım · dokuders", on_load=paths.PathState.load_list)
app.add_page(profile_page, route=PROFILE_PATH, title="Seni nasıl tanıyorum · dokuders", on_load=profile.ProfileState.load_profile)
app.add_page(showcase_list, route=SHOWCASE_PATH, title="Örnek kurslar · dokuders",
             on_load=with_access(showcase.ShowcaseState.load_list))
app.add_page(showcase_course, route=showcase.COURSE_ROUTE, title="Örnek kurs · dokuders",
             on_load=with_access(showcase.ShowcaseState.load_page))
app.add_page(showcase_lesson, route=showcase.LESSON_ROUTE, title="Örnek ders · dokuders",
             on_load=with_access(showcase.ShowcaseState.load_page))
app.add_page(owner, route=OWNER_PATH, title="Giriş · dokuders", on_load=courses.CourseState.open_home)
