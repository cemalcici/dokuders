"""Sayfaların ortak tasarım dilini taşır: yerleşim, üst çubuk, başlıklar, rozetler ve durumlar."""

import logging

import reflex as rx
from reflex.config import get_config
from reflex_components_core.react_router.dom import ReactRouterLink

HOME_PATH = "/"
NEW_COURSE_PATH = "/yeni-kurs"
PATHS_PATH = "/rota"
COURSES_PATH = "/kurslar"
STATUS_PATH = "/durum"
PROFILE_PATH = "/profil"
SHOWCASE_PATH = "/vitrin"
OWNER_PATH = "/giris"
# Ana sayfadaki "Kendi kurulumunu yap" bölümünün çapası; üst çubuktaki "Nasıl kurulur" buraya gider.
INSTALL_ID = "kurulum"
HEADER_HEIGHT = "3.75rem"

# Dosya adı, CSS'teki aile adı ve ağırlık. Dosyalar assets/fonts altından, aynı adresten sunulur (CSP dış font almaz).
FONTS = [("ibm-plex-sans", "IBM Plex Sans", 400), ("ibm-plex-sans", "IBM Plex Sans", 500),
         ("ibm-plex-sans", "IBM Plex Sans", 600), ("familjen-grotesk", "Familjen Grotesk", 600),
         ("jetbrains-mono", "JetBrains Mono", 400)]
# Türkçe harflerin bir bölümü (ğ, ş, İ) latin-ext dosyasındadır; tarayıcı yalnız gereken dosyayı indirir.
FONT_RANGES = {
    "latin": "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+2000-206F, U+20AC, U+2122, "
             "U+2191, U+2193, U+2212, U+2215",
    "latin-ext": "U+0100-0130, U+0132-0151, U+0154-02BA, U+1E00-1E9F, U+1EF2-1EFF, U+20A0-20AB, U+20AD-20C0",
}


def font_faces() -> str:
    """Yazı tipi kurallarını, alt yol yayınında da doğru kalan adreslerle üretir."""
    return "".join(
        f'@font-face {{ font-family: "{family}"; font-weight: {weight}; font-display: swap; unicode-range: {codes}; '
        f'src: url("{get_config().prepend_frontend_path(f"/fonts/{name}-{subset}-{weight}-normal.woff2")}") '
        'format("woff2"); }\n'
        for name, family, weight in FONTS for subset, codes in FONT_RANGES.items()
    )


# Radix tema değişkenleriyle çalışır; açık ve koyu modda aynı kurallar geçerlidir.
GLOBAL_CSS = font_faces() + """
/* Kobalt vurgu, beyaz yazıyla 5,5:1. Kendi color_scheme'i olan öğe de aynı mavi kalsın diye köke yazılmaz. */
[data-accent-color="indigo"] { --accent-9: oklch(52% 0.19 258); --accent-10: oklch(47% 0.19 259);
  --accent-contrast: oklch(98.6% 0.005 250); --accent-indicator: var(--accent-9); --accent-track: var(--accent-9); }
.radix-themes.radix-themes { --color-background: oklch(98.6% 0.005 250); --font-weight-bold: 600;
  --default-font-family: "IBM Plex Sans", system-ui, sans-serif;
  --heading-font-family: "Familjen Grotesk", system-ui, sans-serif;
  --code-font-family: "JetBrains Mono", ui-monospace, monospace; }
.dark .radix-themes.radix-themes { --color-background: oklch(16% 0.012 258); }
/* Alt boşluk, klavyeyle gelinen alanın sabit onay çubuğunun altında kalmasını önler. */
html { scroll-behavior: smooth; scroll-padding-bottom: 7rem; }
/* :where özgüllüğü sıfırlar; bileşenin verdiği max_width bu varsayılanı ezer. */
:where(.dd-wrap) { box-sizing: border-box; width: 100%; max-width: 72rem; margin-inline: auto;
  padding-inline: clamp(1rem, 4vw, 2rem); }
body { -webkit-font-smoothing: antialiased; }
.rt-Badge { gap: .35rem; }
.dd-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
:where(a, button, input, textarea, [role=combobox], [tabindex]):focus-visible {
  outline: 2px solid var(--accent-9); outline-offset: 2px; border-radius: var(--radius-2);
}
.dd-header { backdrop-filter: saturate(1.6) blur(10px); -webkit-backdrop-filter: saturate(1.6) blur(10px);
  background: color-mix(in oklab, var(--color-background) 82%, transparent); }
.dd-nav-link { color: var(--gray-11); text-decoration: none; padding: .4rem .6rem; border-radius: var(--radius-2); }
.dd-nav-link:hover { color: var(--gray-12); background: var(--gray-a3); text-decoration: none; }
.dd-hero { background:
  radial-gradient(60rem 30rem at 85% -10%, var(--accent-a4), transparent 60%),
  radial-gradient(40rem 24rem at -10% 10%, var(--accent-a2), transparent 60%); }
.dd-mark { background: linear-gradient(135deg, var(--accent-9), var(--accent-11)); color: var(--accent-contrast); }
.dd-lift { transition: transform .15s ease, box-shadow .15s ease, border-color .15s ease; }
.dd-lift:hover { transform: translateY(-1px); box-shadow: var(--shadow-3); }
/* Alan kenarı zeminden en az 3:1 ayrılır. */
.rt-TextFieldRoot.rt-variant-surface, .rt-TextAreaRoot.rt-variant-surface, .rt-SelectTrigger.rt-variant-surface {
  box-shadow: inset 0 0 0 1px var(--gray-9); }
.dd-chip { display: inline-flex; align-items: center; gap: .3rem; max-width: 100%;
  padding: .15rem .55rem; border-radius: 999px; font-size: var(--font-size-1); line-height: 1.5;
  background: var(--gray-a3); color: var(--gray-11); border: 1px solid var(--gray-a5); text-decoration: none; }
.dd-chip > span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
a.dd-chip:hover { background: var(--accent-a3); color: var(--accent-11); border-color: var(--accent-a6); }
.dd-prose { font-size: var(--font-size-3); line-height: 1.75; color: var(--gray-12); overflow-wrap: anywhere; }
.dd-prose :where(p, ul, ol, pre, blockquote, table) { margin: 0 0 .9em; }
.dd-prose :where(h1, h2, h3, h4) { margin: 1.2em 0 .5em; line-height: 1.3; }
.dd-prose > :first-child { margin-top: 0; }
.dd-prose > :last-child { margin-bottom: 0; }
.dd-prose :where(ul, ol) { padding-left: 1.4em; }
.dd-prose li { margin: .25em 0; }
.dd-chat .dd-prose { font-size: var(--font-size-2); line-height: 1.6; }
.dd-prose :not(pre) > code { font-size: .88em; }
.dd-prose pre { overflow-x: auto; border-radius: var(--radius-3); }
.dd-code { border-radius: var(--radius-3); overflow: hidden; border: 1px solid var(--gray-a5); }
.dd-code pre { margin: 0 !important; border-radius: 0 !important; overflow-x: auto; font-size: .86rem !important; }
.dd-option { justify-content: flex-start !important; text-align: left; white-space: normal;
  height: auto !important; min-height: 3rem; padding: .75rem 1rem !important; width: 100%; }
/* Cevaplanan quizde öbür şıklar da okunur kalır. */
.dd-option[data-mark=""]:disabled { color: var(--gray-11); }
.dd-option[data-mark="yanlis"]:disabled { background: var(--red-a3); color: var(--red-11);
  box-shadow: inset 0 0 0 1px var(--red-a7); }
.dd-option[data-mark="dogru"]:disabled { background: var(--green-a3); color: var(--green-11);
  box-shadow: inset 0 0 0 1px var(--green-a8); }
.dd-option[data-suggested="true"] { box-shadow: inset 0 0 0 2px var(--accent-8); }
.dd-step-dot { width: 1.75rem; height: 1.75rem; border-radius: 999px; display: grid; place-items: center;
  flex-shrink: 0; font-size: var(--font-size-1); font-weight: 600; }
.dd-step-active .dd-step-dot { animation: dd-pulse 1.8s ease-in-out infinite; }
@keyframes dd-pulse { 0%, 100% { box-shadow: 0 0 0 0 var(--accent-a6); } 50% { box-shadow: 0 0 0 6px transparent; } }
.dd-sticky { position: sticky; top: 3.75rem; z-index: 5;
  background: color-mix(in oklab, var(--color-background) 90%, transparent);
  backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); }
.dd-summary { cursor: pointer; color: var(--gray-11); width: fit-content; border-radius: var(--radius-2); }
.dd-summary:hover { color: var(--accent-11); }
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation: none !important; transition: none !important; scroll-behavior: auto !important; }
}
"""


def nav_link(label: str, href, icon: str, native: bool = False) -> rx.Component:
    """Dar ekranda yalnız simgesi görünen, erişilebilir adı korunan gezinme bağlantısı.

    `native` düz `<a>` üretir; başka sayfadaki çapaya giderken tarayıcı kendi kaydırmasını yapar.
    """
    content = rx.flex(
        rx.icon(icon, size=16, aria_hidden="true"),
        rx.text(label, as_="span", display=rx.breakpoints(initial="none", sm="inline")),
        spacing="2", align="center",
    )
    if native:
        return rx.el.a(content, href=href, aria_label=label, class_name="dd-nav-link",
                       font_size="var(--font-size-2)", font_weight="500")
    return rx.link(content, href=href, aria_label=label, class_name="dd-nav-link", size="2", weight="medium")


def brand(href=HOME_PATH) -> rx.Component:
    """Marka işaretini ve adını verilen adrese bağlar."""
    return rx.link(
        rx.flex(
            rx.center(rx.icon("book-open-check", size=18, aria_hidden="true"),
                      class_name="dd-mark", width="2rem", height="2rem", border_radius="var(--radius-3)"),
            # Dar ekranda yalnız işaret kalır; gezinme simgeleri yatay taşmasın.
            rx.text("dokuders", weight="bold", size="4", color="var(--gray-12)", letter_spacing="-0.02em",
                    display=rx.breakpoints(initial="none", sm="inline")),
            spacing="2", align="center",
        ),
        href=href, aria_label="dokuders ana sayfa", underline="none",
    )


def _short(label: str) -> rx.Component:
    """Düğme etiketini dar ekranda gizler; simge ve erişilebilir ad kalır."""
    return rx.text(label, as_="span", display=rx.breakpoints(initial="none", sm="inline"))


def header() -> rx.Component:
    """Sabit üst çubuk: marka, giriş durumuna göre gezinme ve renk modu düğmesi.

    Erişim etiketi henüz denetlenmemişken ("") hiçbir bağlantı kümesi çizilmez; böylece
    sayfa açılırken yanlış menü bir an bile görünmez.
    """
    # courses bu modülü içe aktarır; döngüyü önlemek için içeride içe aktarılır.
    from dokuders.web.courses import CourseState

    visitor = rx.flex(
        nav_link("Örnek kurslar", SHOWCASE_PATH, "library"),
        nav_link("Nasıl kurulur", f"{HOME_PATH}#{INSTALL_ID}", "server", native=True),
        link_button(_short("Giriş"), OWNER_PATH, icon="log-in", size="2", variant="soft", aria_label="Giriş"),
        spacing="1", align="center",
    )
    owner = rx.flex(
        nav_link("Kurslarım", COURSES_PATH, "book-open"),
        nav_link("Rotalarım", PATHS_PATH, "route"),
        nav_link("Seni tanıyorum", PROFILE_PATH, "user-round"),
        nav_link("Örnek kurslar", SHOWCASE_PATH, "library"),
        link_button(_short("Yeni kurs"), NEW_COURSE_PATH, icon="plus", size="2", aria_label="Yeni kurs"),
        rx.button(rx.icon("log-out", size=14, aria_hidden="true"), _short("Çıkış"), size="2", variant="soft",
                  color_scheme="gray", aria_label="Çıkış", on_click=CourseState.owner_logout),
        spacing="1", align="center",
    )
    return rx.box(
        rx.flex(
            brand(rx.cond(CourseState.access == "owner", COURSES_PATH, HOME_PATH)),
            rx.flex(
                rx.match(CourseState.access, ("none", visitor), ("owner", owner), rx.fragment()),
                rx.color_mode.button(aria_label="Açık veya koyu temaya geç", size="2", variant="ghost"),
                spacing="1", align="center",
            ),
            justify="between", align="center", spacing="3",
            height=HEADER_HEIGHT, class_name="dd-wrap",
        ),
        role="navigation", aria_label="Ana gezinme", class_name="dd-header",
        position="sticky", top="0", z_index="10", border_bottom="1px solid var(--gray-a5)",
    )


def footer() -> rx.Component:
    """Sayfa altında kısa ürün notu ve herkese açık servis durumu bağlantısı."""
    return rx.box(
        rx.flex(
            rx.text("dokuders · Resmî dokümandan kişisel kurs", size="1", color_scheme="gray"),
            rx.flex(
                rx.text("İçerik Türkçe, teknik terimler İngilizce", size="1", color_scheme="gray"),
                rx.link("Durum", href=STATUS_PATH, size="1", color_scheme="gray"),
                spacing="4", align="center", wrap="wrap",
            ),
            justify="between", spacing="2", wrap="wrap", class_name="dd-wrap", padding_y="1.5rem",
        ),
        role="contentinfo", border_top="1px solid var(--gray-a4)",
    )


class ErrorState(rx.State):
    """Olay işleyicilerinin yakalamadığı hatayı bütün sayfalarda bildirir."""

    failed: bool = False

    @rx.event
    def show(self):
        """Hata bildirimini açar."""
        self.failed = True

    @rx.event
    def dismiss(self):
        """Hata bildirimini kapatır."""
        self.failed = False


def backend_error(exception: Exception) -> rx.event.EventSpec:
    """Yakalanmayan hatayı kaydeder ve bildirimini açar.

    Reflex'in varsayılan bildirimi tarayıcıda `eval` ile çalışır, CSP bunu engeller.
    """
    # Bu günlükteki özel veri süzgeci yalnız hata türünü bırakır.
    logging.getLogger("reflex.app").error("Arayüz olayı tamamlanamadı", exc_info=exception)
    return ErrorState.show()


def error_notice() -> rx.Component:
    """Yakalanmayan hatayı sayfanın altında, kapatma düğmesiyle gösterir."""
    return rx.cond(
        ErrorState.failed,
        rx.flex(
            alert("İşlem tamamlanamadı. Biraz sonra tekrar dene."),
            rx.button("Kapat", size="2", variant="soft", color_scheme="gray", on_click=ErrorState.dismiss),
            spacing="2", align="center", justify="center",
            position="fixed", bottom="1rem", left="1rem", right="1rem", z_index="20",
            padding="0.5rem", border_radius="var(--radius-3)", background="var(--color-panel-solid)",
        ),
    )


def layout(content: rx.Component) -> rx.Component:
    """Her sayfayı üst çubuk, içerik alanı ve alt bilgiyle sarar."""
    return rx.flex(
        rx.el.style(GLOBAL_CSS),
        header(),
        rx.box(content, role="main", id="icerik", flex="1", width="100%"),
        footer(),
        error_notice(),
        direction="column", min_height="100vh", background="var(--color-background)",
    )


def page_container(*children, width: str = "48rem", **props) -> rx.Component:
    """İçeriği verilen en fazla genişlikte ortalar ve dikey ritmi korur."""
    return rx.box(
        rx.flex(*children, direction="column", spacing="5", width="100%"),
        max_width=width, class_name="dd-wrap",
        padding_top=rx.breakpoints(initial="1.5rem", md="2.5rem"), padding_bottom=rx.breakpoints(initial="3rem", md="4rem"),
        **props,
    )


def page_header(title, subtitle=None, eyebrow=None, icon: str | None = None) -> rx.Component:
    """Sayfa başlığını, üst etiketi ve açıklamayı tutarlı ölçekle çizer."""
    return rx.flex(
        rx.flex(
            rx.icon(icon, size=14, aria_hidden="true") if icon else rx.fragment(),
            rx.text(eyebrow, size="2", weight="medium"),
            spacing="1", align="center", color="var(--accent-11)",
        ) if eyebrow is not None else rx.fragment(),
        rx.heading(title, as_="h1", size=rx.breakpoints(initial="7", md="8"), letter_spacing="-0.02em"),
        rx.text(subtitle, size="3", color_scheme="gray", max_width="40rem") if subtitle is not None else rx.fragment(),
        direction="column", spacing="2",
    )


def section_title(text, icon: str | None = None, *extra) -> rx.Component:
    """Bölüm başlığını isteğe bağlı simge ve sağdaki ekle çizer."""
    return rx.flex(
        rx.flex(
            rx.icon(icon, size=18, color="var(--accent-11)", aria_hidden="true") if icon else rx.fragment(),
            rx.heading(text, as_="h2", size="5"),
            spacing="2", align="center",
        ),
        *extra,
        justify="between", align="center", spacing="3", wrap="wrap",
    )


def chip(*children, icon: str | None = None, href=None) -> rx.Component:
    """Kaynak ve kanıt için küçük, yuvarlak etiket; adres varsa yeni sekmede açılır."""
    inner = [rx.icon(icon, size=12, aria_hidden="true", flex_shrink="0")] if icon else []
    inner.append(rx.el.span(*children))
    if href is None:
        return rx.el.span(*inner, class_name="dd-chip")
    return rx.link(*inner, href=href, is_external=True, class_name="dd-chip", underline="none")


def alert(message, tone: str = "red", icon: str = "circle-alert", role: str = "alert") -> rx.Component:
    """Uyarı ve hata mesajı için simgeli callout."""
    return rx.callout.root(
        rx.callout.icon(rx.icon(icon, size=16)),
        rx.callout.text(message),
        color_scheme=tone, role=role, variant="surface",
    )


def decision_bar(title: str, text: str, button: rx.Component) -> rx.Component:
    """Onay sorusunu ve düğmesini öneri boyunca ekranın altında tutar; uzun öneride kaydırmak gerekmez."""
    return rx.flex(
        rx.flex(
            rx.heading(title, as_="h2", size="4"),
            rx.text(text, size="2", color_scheme="gray", display=rx.breakpoints(initial="none", sm="block")),
            direction="column", spacing="1", flex="1", min_width="10rem",
        ),
        button,
        justify="between", align="center", spacing="4",
        position="sticky", bottom="0.75rem", z_index="5", padding="0.75rem 1rem",
        background="var(--color-panel-solid)", border="1px solid var(--accent-8)",
        border_radius="var(--radius-4)", box_shadow="var(--shadow-3)",
    )


def busy_line(text) -> rx.Component:
    """Süren işlemi ekran okuyucuya da bildiren satır."""
    return rx.flex(
        rx.spinner(size="2"), rx.text(text, size="2", color_scheme="gray"),
        spacing="2", align="center", role="status",
    )


def empty_state(icon: str, title, text, *actions) -> rx.Component:
    """Boş veya bekleyen durumu ortalanmış simge, başlık ve eylemle gösterir."""
    return rx.card(
        rx.flex(
            rx.center(rx.icon(icon, size=22, aria_hidden="true"), width="3rem", height="3rem",
                      border_radius="999px", background="var(--accent-a3)", color="var(--accent-11)"),
            rx.heading(title, as_="h2", size="4", text_align="center"),
            rx.text(text, size="2", color_scheme="gray", text_align="center", max_width="28rem"),
            *actions,
            direction="column", align="center", spacing="3", padding="1.5rem 0.5rem",
        ),
        size="3",
    )


def skeleton_lines(count: int = 3) -> rx.Component:
    """Yükleme sırasında içeriğin yerini tutan iskelet satırları."""
    return rx.flex(
        *[rx.skeleton(rx.box(height="1.1rem"), width=f"{100 - index * 15}%", loading=True) for index in range(count)],
        direction="column", spacing="3", role="status", aria_label="Yükleniyor",
    )


def link_button(label, href, icon: str | None = None, trailing: str | None = None, **props) -> rx.Component:
    """Düğme görünümlü tek bir bağlantı; iç içe etkileşimli öğe oluşturmaz."""
    parts = [rx.icon(icon, size=16, aria_hidden="true")] if icon else []
    parts.append(label)
    if trailing:
        parts.append(rx.icon(trailing, size=16, aria_hidden="true"))
    # Radix Link'i araya koymak düğme rengini ezer; doğrudan router bağlantısı tek <a> üretir.
    return rx.button(ReactRouterLink.create(*parts, to=href), as_child=True, **props)


def _md_image(value, **props) -> rx.Component:
    """Model çıktısındaki görseli yüklemeden yalnız alt metniyle gösterir."""
    alt = rx.Var(_js_expr="(props.alt || 'görsel')", _var_type=str)
    return rx.text("[Görsel: ", alt, "]", as_="span", size="1", color_scheme="gray")


def _md_link(value, **props) -> rx.Component:
    """Yalnız http(s) bağlantısını yeni sekmede, yönlendiren bilgisi ve güven sinyali vermeden açar.

    react-markdown `javascript:` adresini zaten boşaltır; mailto/xmpp gibi öbür şemalar ve
    göreli adresler de burada bağlantı olmaz, metin düz yazı olarak kalır.
    """
    web = rx.Var(_js_expr="/^https?:\\/\\//i.test(props.href || '')", _var_type=bool)
    href = rx.Var(_js_expr="props.href", _var_type=str)
    # Dış span markdown özelliklerini alır; bağlantıya yalnız denetlenen adres geçer.
    link = rx.link(value, is_external=True, rel="noopener noreferrer nofollow", custom_attrs={"href": href})
    return rx.text(rx.cond(web, link, value), as_="span")


SAFE_MARKDOWN_MAP = {"img": _md_image, "a": _md_link}


def inline_code(text: rx.Var[str]) -> rx.Component:
    """Düz metnin ters tırnaklı parçalarını kod olarak, kalanını olduğu gibi çizer.

    Blok öğe ve bağlantı üretmez; düğme ve başlık içinde kullanılabilir.
    """
    # Yakalama grubu yüzünden tek sıradaki parçalar kodun kendisidir.
    parts = rx.Var(_js_expr=f"{text}.split(/`([^`]+)`/)", _var_type=list[str], _var_data=text._get_all_var_data())
    return rx.foreach(parts, lambda part, index: rx.cond(
        index % 2 == 1, rx.code(part, color="inherit", overflow_wrap="anywhere"), part,
    ))


def safe_markdown(text) -> rx.Component:
    """Model ve öğrenci metnini ham HTML ve uzak görsel yüklemeden markdown olarak çizer."""
    # Ham HTML kapalı: <img>, <iframe>, <form> metin olarak kalır; görseller isteğe dönüşmez.
    return rx.markdown(text, use_raw=False, component_map=SAFE_MARKDOWN_MAP)
