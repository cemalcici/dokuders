"""Ana sayfada ürünün ne yaptığını, kurs adımlarını ve "kendi kurulumun" modelini anlatır.

dokuders artık herkesin kendi bilgisayarına ya da sunucusuna Docker ile kurduğu bir
uygulamadır. Her kurulum kendi sahip şifresiyle (`OWNER_KEY`) korunur; kurs oluşturmak
için o kurulumun sahibi olarak giriş yapılır. Ziyaretçi kurs oluşturamaz, yalnız sahibin
vitrine eklediği örnek kursları salt okunur gezer.

Sahip girişliyken ana sayfa kurulum ve giriş çağrıları yerine sahibin eylemlerini gösterir.
Sayfa yalnız `CourseState.access` etiketini okur; ziyaretçiye hiçbir kişisel veri gitmez.
"""

import reflex as rx

from dokuders.web.courses import CourseState
from dokuders.web.ui import (
    COURSES_PATH,
    NEW_COURSE_PATH,
    OWNER_PATH,
    PATHS_PATH,
    SHOWCASE_PATH,
    link_button,
)

INSTALL_ID = "kurulum"
# F18'de bu metin doküman sitesindeki kurulum sayfasının bağlantısıyla değişecek.
INSTALL_NOTE = "Kurulum: README"
INSTALL_STEPS = [
    ("container", "Docker ile kur", "Depoyu kendi bilgisayarına ya da VDS'ine indir, Docker Compose ile ayağa kaldır."),
    ("key-round", "Sahip şifreni belirle", "Kurulumun .env dosyasına kendi OWNER_KEY'ini yaz; kurulum bu şifreyle korunur."),
    ("log-in", "Giriş yap", "Kendi kurulumunda şifrenle gir; kurslarını, rotalarını ve profilini yalnız sen görürsün."),
]

STEPS = [
    ("message-circle-question", "Grilling",
     "Hedefini yazarsın. Kısa sorularla seviyen, kapsamın ve beklentin netleşir."),
    ("file-search", "Kapsam raporu",
     "Dokümanın içindekilerine bakar. Kapsananı kanıtıyla, dokümanda olmayanı “yok” diye listeler."),
    ("list-checks", "Onay",
     "Modül ve ders planını onaylarsın ya da değişiklik istersin. Onaydan sonra yalnız gereken sayfalar yüklenir."),
    ("graduation-cap", "Dersler ve quizler",
     "Her ders kaynaklı anlatım, quiz, kod tahmini ve alıştırma bloklarıyla gelir."),
]

PRINCIPLES = [
    ("link", "Doğrunun kaynağı doküman", "Dersteki iddialar doküman parçalarına dayanır ve kaynağına bağlanır."),
    ("circle-help", "Bilmediğini söyler", "Dokümanda bulunmayan konu boşlukla doldurulmaz, raporda açıkça yazar."),
    ("languages", "Türkçe anlatım, İngilizce terim", "Teknik terimler kurs sözlüğüyle tutarlı kalır."),
]


def install_button(size: str) -> rx.Component:
    """Aynı sayfadaki kurulum bölümüne kaydıran düğme; düz çapa tarayıcının kendi kaydırmasını kullanır."""
    return rx.button(rx.el.a(rx.icon("server", size=16, aria_hidden="true"), "Kendi kurulumunu yap",
                             href=f"#{INSTALL_ID}"), as_child=True, size=size)


def is_owner() -> rx.Var[bool]:
    """Sahip girişi doğrulanmış mı? Etiket denetlenmeden önce ziyaretçi görünümü çizilir."""
    return CourseState.access == "owner"


def owner_actions(size: str) -> rx.Component:
    """Sahibin ana sayfadaki eylemleri: yeni kurs, kursları ve rotaları."""
    return rx.flex(
        link_button("Yeni kurs", NEW_COURSE_PATH, icon="circle-plus", size=size),
        link_button("Kurslarım", COURSES_PATH, icon="book-open", size=size, variant="soft"),
        link_button("Rotalarım", PATHS_PATH, icon="route", size=size, variant="soft"),
        spacing="3", align="center", wrap="wrap",
    )


def preview_lesson(title: str, status: str, tone: str) -> rx.Component:
    """Örnek kurs kartındaki bir ders satırı."""
    return rx.flex(
        rx.text(title, size="2", truncate=True),
        rx.badge(status, color_scheme=tone, variant="soft", radius="full"),
        justify="between", align="center", spacing="2",
    )


def preview_card() -> rx.Component:
    """Kurs, modül ve ders yapısını gösteren statik örnek."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.badge("Örnek kurs yapısı", variant="outline", radius="full"),
                rx.text("2/5 ders", size="1", color_scheme="gray"),
                justify="between", align="center",
            ),
            rx.heading("PySpark ile unit test", size="4", as_="p"),
            rx.progress(value=40, size="1", aria_label="Örnek ilerleme"),
            rx.separator(size="4"),
            rx.text("Modül 1 · Test ortamı", size="1", weight="bold", color_scheme="gray"),
            preview_lesson("SparkSession fixture", "Tamamlandı", "green"),
            preview_lesson("DataFrame karşılaştırma", "Tamamlandı", "green"),
            rx.text("Modül 2 · Dönüşümleri test etmek", size="1", weight="bold", color_scheme="gray"),
            preview_lesson("Saf fonksiyonlara ayırmak", "Hazır", "teal"),
            preview_lesson("Kenar durumları", "Planlandı", "gray"),
            rx.callout.root(
                rx.callout.icon(rx.icon("file-x", size=14)),
                rx.callout.text("Dokümanda yok · CI entegrasyonu", size="1"),
                color_scheme="amber", size="1", variant="surface",
            ),
            direction="column", spacing="3",
        ),
        size="3", width="100%", max_width="24rem", box_shadow="var(--shadow-5)",
        aria_label="Örnek kurs yapısı",
    )


def hero() -> rx.Component:
    """Değer önerisi, ana eylem ve örnek kurs kartı."""
    return rx.box(
        rx.grid(
            rx.flex(
                rx.badge(rx.icon("sparkles", size=12), "Dokümandan kişisel kurs", radius="full", size="2",
                         width="fit-content"),
                rx.heading(
                    "Resmî dokümantasyonu sana özel bir kursa çevir.",
                    as_="h1", font_size="clamp(2rem, 1.1rem + 2.6vw, 3.25rem)", letter_spacing="-0.03em",
                    line_height="1.08", text_wrap="balance",
                ),
                rx.text(
                    "Ne öğrenmek istediğini yaz. dokuders seni kısa bir görüşmeyle tanır, dokümanda neyin olup "
                    "olmadığını raporlar, müfredatı onayına sunar ve dersleri quizlerle birlikte hazırlar.",
                    size=rx.breakpoints(initial="3", md="4"), color_scheme="gray", max_width="34rem",
                ),
                rx.cond(
                    is_owner(),
                    owner_actions("4"),
                    rx.fragment(
                        rx.flex(
                            install_button("4"),
                            link_button("Örnek kursları gez", SHOWCASE_PATH, icon="library", size="4",
                                        variant="soft"),
                            link_button("Giriş", OWNER_PATH, icon="log-in", size="4", variant="ghost"),
                            spacing="4", align="center", wrap="wrap",
                        ),
                        rx.text("Örnek kurslar giriş istemez. Kendi kursların için dokuders'i kendin kurarsın; "
                                "kurulum senin şifrenle korunur.", size="2", color_scheme="gray",
                                margin_top="-0.75rem"),
                    ),
                ),
                direction="column", spacing="5", justify="center",
            ),
            rx.flex(preview_card(), justify=rx.breakpoints(initial="start", md="end")),
            columns=rx.breakpoints(initial="1", md="2"), spacing="7", align="center",
            class_name="dd-wrap", padding_y=rx.breakpoints(initial="2.5rem", md="4.5rem"),
        ),
        class_name="dd-hero",
    )


def step_card(number: int, icon: str, title: str, text: str) -> rx.Component:
    """Nasıl çalışır şeridindeki numaralı adım."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.center(rx.icon(icon, size=18, aria_hidden="true"), width="2.25rem", height="2.25rem",
                          border_radius="var(--radius-3)", background="var(--accent-a3)", color="var(--accent-11)"),
                rx.text(f"0{number}", size="5", weight="bold", color="var(--gray-a8)", aria_hidden="true"),
                justify="between", align="center",
            ),
            rx.heading(title, as_="h3", size="4"),
            rx.text(text, size="2", color_scheme="gray"),
            direction="column", spacing="4",
        ),
        size="2", class_name="dd-lift", height="100%",
    )


def how_it_works() -> rx.Component:
    """Kursun dört adımını sıralı kartlarla anlatır."""
    return rx.box(
        rx.flex(
            rx.text("Nasıl çalışır", size="2", weight="medium", color="var(--accent-11)"),
            rx.heading("Hedeften ilk derse dört adım", as_="h2", size="7", letter_spacing="-0.02em"),
            direction="column", spacing="2", margin_bottom="1.5rem",
        ),
        rx.grid(
            *[step_card(index + 1, *step) for index, step in enumerate(STEPS)],
            columns=rx.breakpoints(initial="1", sm="2", lg="4"), spacing="4",
        ),
        id="nasil-calisir", class_name="dd-wrap", padding_y="3rem", scroll_margin_top="4rem",
    )


def principles() -> rx.Component:
    """Ürünün değişmez ilkelerini kısa maddelerle gösterir."""
    return rx.box(
        rx.grid(
            *[
                rx.flex(
                    rx.icon(icon, size=20, color="var(--accent-11)", aria_hidden="true", flex_shrink="0"),
                    rx.flex(rx.text(title, weight="bold", size="3"), rx.text(text, size="2", color_scheme="gray"),
                            direction="column", spacing="1"),
                    spacing="3",
                )
                for icon, title, text in PRINCIPLES
            ],
            columns=rx.breakpoints(initial="1", md="3"), spacing="6",
            class_name="dd-wrap", padding_y="2.5rem",
        ),
        background="var(--gray-a2)", border_top="1px solid var(--gray-a4)", border_bottom="1px solid var(--gray-a4)",
    )


def install() -> rx.Component:
    """Kendi kurulumunu yapma adımlarını ve kurulum belgesinin yerini gösterir."""
    return rx.box(
        rx.flex(
            rx.text("Kendi kurulumun", size="2", weight="medium", color="var(--accent-11)"),
            rx.heading("Kendi kurulumunu yap", as_="h2", size="7", letter_spacing="-0.02em"),
            rx.text("Kurs oluşturmak için dokuders'i kendin kurarsın. Bu sitedeki kurslar kurulumun sahibine "
                    "aittir; ziyaretçi burada kurs oluşturamaz.", size="3", color_scheme="gray", max_width="40rem"),
            direction="column", spacing="2", margin_bottom="1.5rem",
        ),
        rx.grid(
            *[step_card(index + 1, *step) for index, step in enumerate(INSTALL_STEPS)],
            columns=rx.breakpoints(initial="1", md="3"), spacing="4",
        ),
        rx.text(INSTALL_NOTE, size="2", weight="medium", margin_top="1rem"),
        id=INSTALL_ID, class_name="dd-wrap", padding_y="3rem", scroll_margin_top="4rem",
    )


def closing() -> rx.Component:
    """Sayfa sonunda kurulum, vitrin ve giriş çağrısı."""
    return rx.flex(
        rx.heading("Kendi kurulumunda öğrenmek istediğin şeyi yazarak başla.", as_="h2", size="6",
                   text_align="center"),
        rx.text("Kurs, sen onaylamadan derse dönüşmez.", size="3", color_scheme="gray", text_align="center"),
        rx.cond(
            is_owner(),
            owner_actions("3"),
            rx.flex(
                install_button("3"),
                link_button("Örnek kursları gez", SHOWCASE_PATH, icon="library", size="3", variant="soft"),
                link_button("Giriş", OWNER_PATH, icon="log-in", size="3", variant="ghost"),
                spacing="3", justify="center", wrap="wrap",
            ),
        ),
        direction="column", align="center", spacing="3", class_name="dd-wrap", padding_y="4rem",
    )


def page() -> rx.Component:
    """Ana sayfanın bölümlerini sırayla dizer; sahip zaten kurulum yaptığı için kurulum bölümünü görmez."""
    return rx.box(hero(), how_it_works(), rx.cond(is_owner(), rx.fragment(), install()), principles(), closing())
