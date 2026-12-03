"""“Seni nasıl tanıyorum” sayfası: öğrenci modelini kanıtıyla gösterir ve düzeltmeyi alır.

Sayfa yalnız `api/profile.py` servislerini çağırır. Hakimiyet, gözlem ve öğretme notu
sunucudan geldiği gibi gösterilir; düzeltme bir öğrenme olayı olarak yazılır ve sonucu
servisin döndürdüğü güncel profille anında ekrana gelir.
"""

import asyncio
from dataclasses import dataclass, field

import reflex as rx

from dokuders.api import profile as service
from dokuders.web.courses import CourseState, access_bar, access_gate, call_service
from dokuders.web.ui import (
    NEW_COURSE_PATH, PROFILE_PATH, alert, empty_state, link_button, page_container, page_header, safe_markdown,
    section_title, skeleton_lines,
)
TEXT_LIMIT = 500
_MONTHS = ("Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara")
# Panelde görünen grup sırası: önce dersleri en çok etkileyen yanılgılar.
KIND_ORDER = ("misconception", "preference", "goal", "background", "note")
KIND_TITLES = {
    "misconception": "Yanılgılar", "preference": "Tercihler", "goal": "Hedefler",
    "background": "Geçmiş ve beyanlar", "note": "Notlar",
}
EVENT_LABELS = {
    "quiz_attempt": "Quiz", "exercise_feedback": "Alıştırma", "grilling_answer": "Görüşme",
    "chat_question": "Sohbet", "course_requested": "Kurs isteği", "lesson_completed": "Ders",
    "learner_correction": "Düzeltmen", "background_imported": "Özgeçmiş", "curriculum_decision": "Müfredat",
    "code_prediction": "Kod tahmini",
}


@dataclass
class ConceptRow:
    """Bir kavramın terimini, yüzde hakimiyetini ve deneme sayısını taşır."""

    term: str
    percent: int
    attempts: int


@dataclass
class EvidenceRow:
    """Gözlemi destekleyen olayın kısa özetini, türünü ve tarihini taşır."""

    summary: str
    label: str
    date: str


@dataclass
class ObservationRow:
    """Paneldeki tek gözlemin görünen alanlarını taşır."""

    id: str
    kind: str
    text: str
    confidence: int
    locked: bool
    evidence: list[EvidenceRow] = field(default_factory=list)


@dataclass
class ObservationGroup:
    """Aynı türdeki etkin gözlemleri başlığıyla birlikte taşır."""

    kind: str
    title: str
    observations: list[ObservationRow] = field(default_factory=list)


def short_date(value: str) -> str:
    """ISO zaman damgasını “1 Ara 2026” biçimine çevirir; bozuksa boş döner."""
    try:
        year, month, day = value[:10].split("-")
        return f"{int(day)} {_MONTHS[int(month) - 1]} {year}"
    except (ValueError, IndexError):
        return ""


def observation_row(item: dict) -> ObservationRow:
    """Servisin gözlem kaydını panel satırına çevirir."""
    return ObservationRow(
        id=item["id"], kind=item["kind"], text=item["text"], confidence=round(item["confidence"] * 100),
        locked=bool(item["locked"]),
        evidence=[
            EvidenceRow(event["summary"], EVENT_LABELS.get(event["kind"], "Olay"), short_date(event["created_at"]))
            for event in item["evidence"]
        ],
    )


class ProfileState(CourseState):
    """Profil panelinin verisini, düzenlenen gözlemi ve hata durumunu tutar.

    Oturum kimliği (`_identity`) kurs sayfalarıyla aynı çerezden gelir; böylece panel
    yalnız o tarayıcının öğrencisinin modelini görür.

    Okuma ve yazmalar arka plan olayıdır ve sırasız dönebilir: temizlemeden önce başlayan
    bir okuma temizlemeden sonra dönüp silinen notu geri çizebilir. Bunu önlemek için her
    okuma ve yazma `_profile_request` sayacını artırıp kendi numarasını alır; sonucu ya da
    hatası yalnız numara hâlâ en yeniyse state'e işlenir. Eski isteğin cevabı sessizce
    atılır, çünkü daha yeni bir istek zaten daha güncel profili getirecektir.
    """

    profile_status: str = "loading"
    profile_error: str = ""
    concepts: list[ConceptRow] = []
    groups: list[ObservationGroup] = []
    retired: list[ObservationRow] = []
    teaching_notes: str = ""
    editing: str = ""
    saving: str = ""
    _profile_request: int = 0

    def _apply(self, data: dict):
        """Servis profilini kavram, gruplu gözlem, emekli gözlem ve not alanlarına dağıtır.

        Args:
            data: `get_profile` ya da `correct_observation` dönüşü.
        """
        # En düşük hakimiyet önce: öğrencinin çalışması gereken yer üstte görünür.
        self.concepts = [
            ConceptRow(item["term"], round(item["score"] * 100), item["attempts"])
            for item in sorted(data["concepts"], key=lambda item: (item["score"], item["term"].lower()))
        ]
        active = [item for item in data["observations"] if item["status"] == "active"]
        self.groups = [
            ObservationGroup(kind, KIND_TITLES[kind], [
                observation_row(item)
                for item in sorted(active, key=lambda item: -item["confidence"]) if item["kind"] == kind
            ])
            for kind in KIND_ORDER if any(item["kind"] == kind for item in active)
        ]
        self.retired = [observation_row(item) for item in data["observations"] if item["status"] == "retired"]
        self.teaching_notes = data["teaching_notes"].strip()
        empty = not (self.concepts or self.groups or self.retired or self.teaching_notes)
        self.profile_status = "empty" if empty else "ready"

    def _failed(self, error: Exception) -> str:
        """Anahtar reddedildiyse profil yerine anahtar formunu açar; hata formda gösterilir."""
        message = super()._failed(error)
        if self.access == "expired":
            self.profile_status = "locked"
            return ""
        return message

    def _next_request(self) -> int:
        """Yeni bir okuma ya da yazma için sıra numarası alır; `async with self` içinde çağrılır."""
        self._profile_request += 1
        return self._profile_request

    @rx.event(background=True)
    async def load_profile(self):
        """Sayfa açılınca öğrencinin profilini servis katmanından okur.

        Sonuç ya da hata, bu okuma sürerken başka bir okuma veya yazma başladıysa atılır.
        """
        async with self:
            request = self._next_request()
            self.profile_status = "loading"
            self.profile_error = ""
            self.editing = ""
            if not self._refresh_access():
                self.profile_status = "locked"
                return
            identity = self._identity()
        try:
            data = await asyncio.to_thread(call_service, identity, service.get_profile)
            async with self:
                if request == self._profile_request:
                    self._apply(data)
        except Exception as error:
            async with self:
                if request == self._profile_request:
                    self.profile_status = "error"
                    self.profile_error = self._failed(error)

    @rx.event
    def start_edit(self, observation_id: str):
        """Seçilen gözlemin metin düzenleme formunu açar."""
        self.editing = observation_id
        self.profile_error = ""

    @rx.event
    def cancel_edit(self):
        """Düzenleme formunu değişiklik yapmadan kapatır."""
        self.editing = ""

    async def _correct(self, observation_id: str, action: str, text: str | None):
        """Düzeltmeyi servise yollar ve dönen güncel profili hemen çizer.

        Servisin döndürdüğü profil ya da doğrulama hatası (ör. 500 karakteri aşan metin)
        yalnız bu yazma hâlâ en yeni istekse çizilir. `saving` her durumda sıfırlanır:
        yazmalar bu bayrakla zaten tek tek yürür.

        Args:
            observation_id: Düzeltilen ya da kaldırılan gözlem.
            action: `edit` ya da `retire`.
            text: Düzenlemede öğrencinin yeni metni.
        """
        async with self:
            if self.saving:
                return
            request = self._next_request()
            self.saving = observation_id
            self.profile_error = ""
            identity = self._identity()
        try:
            data = await asyncio.to_thread(
                call_service, identity, service.correct_observation,
                observation_id=observation_id, action=action, text=text,
            )
            async with self:
                if request == self._profile_request:
                    self._apply(data)
                    self.editing = ""
        except Exception as error:
            async with self:
                if request == self._profile_request:
                    self.profile_error = self._failed(error)
        finally:
            async with self:
                self.saving = ""

    @rx.event(background=True)
    async def save_edit(self, observation_id: str, form: dict[str, str]):
        """Düzenlenen metni gözlemin yeni ve kilitli metni olarak kaydeder.

        Metin kesilmez: formdaki `max_length` sınırı tarayıcıda tutar, sınırı aşan metin
        gelirse servisin 422 doğrulama hatası panelde gösterilir ve öğrencinin yazdığı
        sessizce kısalmaz.
        """
        text = (form.get("text") or "").strip()
        if not text:
            async with self:
                self.profile_error = "Düzeltme metni boş olamaz."
            return
        await self._correct(observation_id, "edit", text)

    @rx.event(background=True)
    async def clear_notes(self):
        """Onaydan sonra öğretme notlarını temizler ve profili yeniden okur.

        `clear_teaching_notes` hiçbir şey döndürmez (None); bu yüzden temizlemenin ardından
        güncel profil aynı istek numarasıyla okunur. Temizlemeden önce başlamış bir okuma
        sonradan dönse bile numarası eski olduğu için silinen notu geri çizemez.
        """
        async with self:
            if self.saving:
                return
            request = self._next_request()
            self.saving = "notes"
            self.profile_error = ""
            identity = self._identity()
        try:
            await asyncio.to_thread(call_service, identity, service.clear_teaching_notes)
            data = await asyncio.to_thread(call_service, identity, service.get_profile)
            async with self:
                if request == self._profile_request:
                    self._apply(data)
        except Exception as error:
            async with self:
                if request == self._profile_request:
                    self.profile_error = self._failed(error)
        finally:
            async with self:
                self.saving = ""

    @rx.event(background=True)
    async def retire(self, observation_id: str):
        """Gözlemi emekliye ayırır; sonraki yansıtmalar onu geri getiremez."""
        await self._correct(observation_id, "retire", None)


def concept_row(concept: rx.Var[ConceptRow]) -> rx.Component:
    """Kavram terimini, hakimiyet çubuğunu ve deneme sayısını tek satırda çizer."""
    return rx.el.li(
        rx.flex(
            rx.flex(
                rx.code(concept.term, variant="ghost", size="2", weight="medium"),
                rx.text(concept.percent, "%", size="2", weight="bold",
                        color=rx.cond(concept.percent >= 80, "var(--green-11)",
                                      rx.cond(concept.percent < 50, "var(--amber-11)", "var(--gray-12)"))),
                justify="between", align="center", spacing="2",
            ),
            rx.progress(
                value=concept.percent, max=100, size="2",
                color_scheme=rx.cond(concept.percent >= 80, "green", rx.cond(concept.percent < 50, "amber", "teal")),
                aria_label=f"{concept.term} hakimiyeti yüzde {concept.percent}",
            ),
            rx.text(concept.attempts, " deneme", size="1", color_scheme="gray"),
            direction="column", spacing="1",
        ),
        list_style="none",
    )


def evidence_item(event: rx.Var[EvidenceRow]) -> rx.Component:
    """Kanıt olayını türü, özeti ve tarihiyle listeler."""
    return rx.el.li(
        rx.flex(
            rx.badge(event.label, variant="surface", color_scheme="gray", radius="full", flex_shrink="0"),
            rx.text(event.summary, size="2", flex="1", min_width="0"),
            rx.text(event.date, size="1", color_scheme="gray", flex_shrink="0", white_space="nowrap"),
            spacing="2", align="start", wrap="wrap",
        ),
        list_style="none",
    )


def evidence_list(item: rx.Var[ObservationRow]) -> rx.Component:
    """Kanıt olaylarını varsayılan olarak kapalı, klavyeyle açılabilir bir listede gösterir."""
    return rx.el.details(
        rx.el.summary(
            rx.text("Kanıt (", item.evidence.length(), " olay)", size="1", weight="medium", as_="span"),
            class_name="dd-summary",
        ),
        rx.el.ul(
            rx.foreach(item.evidence, evidence_item),
            padding="0", margin="0.5rem 0 0", display="flex", flex_direction="column", row_gap="0.5rem",
        ),
    )


def confidence_badge(item: rx.Var[ObservationRow]) -> rx.Component:
    """Gözleme duyulan güveni yüzde olarak gösterir; öğrencinin yeteneği değildir."""
    return rx.tooltip(
        rx.badge(rx.icon("gauge", size=12, aria_hidden="true"), "Güven %", item.confidence,
                 variant="soft", color_scheme="gray", radius="full"),
        content="Bu gözlemin doğru olduğuna dair ne kadar emin olduğum",
    )


def edit_form(item: rx.Var[ObservationRow]) -> rx.Component:
    """Gözlem metnini düzeltme formu; kaydedince gözlem kilitlenir."""
    field_id = "duzelt-" + item.id
    return rx.form(
        rx.flex(
            rx.el.label(rx.text("Doğru olan ne?", size="1", weight="medium", color_scheme="gray"), html_for=field_id),
            rx.text_area(id=field_id, name="text", default_value=item.text, max_length=TEXT_LIMIT, rows="3",
                         required=True, auto_focus=True),
            rx.flex(
                rx.button(rx.icon("check", size=14), "Kaydet", type="submit", size="2",
                          loading=ProfileState.saving == item.id),
                rx.button("Vazgeç", type="button", size="2", variant="soft", color_scheme="gray",
                          on_click=ProfileState.cancel_edit),
                spacing="2",
            ),
            direction="column", spacing="2",
        ),
        on_submit=lambda form: ProfileState.save_edit(item.id, form),
    )


def observation_card(item: rx.Var[ObservationRow]) -> rx.Component:
    """Etkin gözlemi metni, güveni, kilidi, kanıtı ve düzeltme düğmeleriyle çizer."""
    editing = ProfileState.editing == item.id
    return rx.card(
        rx.flex(
            rx.cond(
                editing,
                edit_form(item),
                rx.box(safe_markdown(item.text), class_name="dd-prose"),
            ),
            rx.flex(
                rx.flex(
                    confidence_badge(item),
                    rx.cond(item.kind == "background", rx.badge(
                        rx.icon("shield-question", size=12, aria_hidden="true"), "Doğrulanmadı",
                        color_scheme="amber", variant="soft", radius="full",
                    )),
                    rx.cond(item.locked, rx.badge(
                        rx.icon("lock", size=12, aria_hidden="true"), "Senin düzeltmen",
                        color_scheme="iris", variant="soft", radius="full",
                    )),
                    spacing="2", wrap="wrap", align="center",
                ),
                rx.cond(~editing, rx.flex(
                    rx.button(rx.icon("pencil", size=14, aria_hidden="true"), "Düzelt", size="1", variant="soft",
                              aria_label="Gözlemi düzelt: " + item.text, on_click=ProfileState.start_edit(item.id),
                              disabled=ProfileState.saving != ""),
                    rx.button(rx.icon("trash-2", size=14, aria_hidden="true"), "Kaldır", size="1", variant="soft",
                              color_scheme="red", aria_label="Gözlemi kaldır: " + item.text,
                              on_click=ProfileState.retire(item.id), loading=ProfileState.saving == item.id,
                              disabled=ProfileState.saving != ""),
                    spacing="2",
                )),
                justify="between", align="center", spacing="2", wrap="wrap",
            ),
            rx.cond(item.evidence.length() > 0, evidence_list(item)),
            direction="column", spacing="3",
        ),
        size="2",
    )


def group_icon(kind) -> rx.Component:
    """Gözlem türüne uygun simgeyi seçer."""
    return rx.match(
        kind,
        ("misconception", rx.icon("circle-help", size=18, aria_hidden="true")),
        ("preference", rx.icon("sliders-horizontal", size=18, aria_hidden="true")),
        ("goal", rx.icon("target", size=18, aria_hidden="true")),
        ("background", rx.icon("briefcase", size=18, aria_hidden="true")),
        rx.icon("notebook-pen", size=18, aria_hidden="true"),
    )


def observation_group(group: rx.Var[ObservationGroup]) -> rx.Component:
    """Aynı türdeki etkin gözlemleri başlık ve açıklamayla gruplar."""
    return rx.flex(
        rx.flex(
            rx.box(group_icon(group.kind), color="var(--accent-11)", display="flex"),
            rx.heading(group.title, as_="h3", size="4"),
            rx.badge(group.observations.length(), variant="soft", radius="full", color_scheme="gray"),
            spacing="2", align="center",
        ),
        rx.cond(group.kind == "background", rx.text(
            "Kendin hakkında söylediklerin. Kavram hakimiyetine sayılmaz; quizler doğrular ya da çürütür.",
            size="2", color_scheme="gray",
        )),
        rx.foreach(group.observations, observation_card),
        direction="column", spacing="3", as_="section",
    )


def retired_item(item: rx.Var[ObservationRow]) -> rx.Component:
    """Emekliye ayrılmış gözlemi soluk ve salt okunur gösterir."""
    return rx.el.li(
        rx.flex(
            rx.box(safe_markdown(item.text), class_name="dd-prose", flex="1", min_width="0", opacity="0.65",
                   font_size="var(--font-size-2)", text_decoration="line-through"),
            rx.cond(item.locked, rx.badge("Sen kaldırdın", color_scheme="gray", variant="outline", radius="full"),
                    rx.badge("Artık geçerli değil", color_scheme="gray", variant="outline", radius="full")),
            spacing="2", align="start", justify="between", wrap="wrap",
        ),
        list_style="none",
    )


def clear_notes_button() -> rx.Component:
    """Öğretme notlarını silmeden önce onay isteyen düğme ve iletişim kutusu."""
    return rx.alert_dialog.root(
        rx.alert_dialog.trigger(rx.button(
            rx.icon("eraser", size=14, aria_hidden="true"), "Notları temizle", size="1", variant="soft",
            color_scheme="red", loading=ProfileState.saving == "notes", disabled=ProfileState.saving != "",
        )),
        rx.alert_dialog.content(
            rx.alert_dialog.title("Öğretme notları temizlensin mi?"),
            rx.alert_dialog.description(
                "Sana neyin işe yaradığına dair notlarım silinir ve geri alınamaz. Gözlemlerin ve kavram "
                "hakimiyetin değişmez.", size="2",
            ),
            rx.flex(
                rx.alert_dialog.cancel(rx.button("Vazgeç", variant="soft", color_scheme="gray")),
                rx.alert_dialog.action(rx.button("Temizle", color_scheme="red", on_click=ProfileState.clear_notes)),
                spacing="3", justify="end", margin_top="1rem",
            ),
            max_width="26rem",
        ),
    )


def profile_content() -> rx.Component:
    """Dolu profilin bölümlerini sırayla çizer."""
    state = ProfileState
    return rx.flex(
        rx.cond(state.concepts.length() > 0, rx.card(
            rx.flex(
                section_title("Kavram hakimiyeti", "chart-no-axes-column"),
                rx.text("Quiz ve alıştırma cevaplarından hesaplanır; ilk denemede doğru cevap en çok sayılır.",
                        size="2", color_scheme="gray"),
                rx.el.ul(
                    rx.foreach(state.concepts, concept_row),
                    display="grid", grid_template_columns="repeat(auto-fill, minmax(14rem, 1fr))",
                    column_gap="1.5rem", row_gap="1.25rem", padding="0", margin="0",
                ),
                direction="column", spacing="4",
            ),
            size="3", as_="section", aria_label="Kavram hakimiyeti",
        )),
        rx.cond(state.groups.length() > 0, rx.flex(
            section_title("Hakkında fark ettiklerim", "sparkles"),
            rx.text("Her gözlem gerçek bir cevabına ya da sözüne dayanır. Yanlışsa düzelt ya da kaldır; "
                    "düzelttiğini sonraki yorumlarım değiştiremez.", size="2", color_scheme="gray"),
            rx.foreach(state.groups, observation_group),
            direction="column", spacing="5",
        )),
        rx.cond(state.teaching_notes != "", rx.card(
            rx.flex(
                section_title("Öğretme notlarım", "notebook-text", clear_notes_button()),
                rx.text("Sana neyin işe yaradığına dair kendi notlarım. Dersleri yazarken okurum.",
                        size="2", color_scheme="gray"),
                rx.box(safe_markdown(state.teaching_notes), class_name="dd-prose", font_size="var(--font-size-2)"),
                direction="column", spacing="3",
            ),
            size="3", as_="section", aria_label="Öğretme notları", variant="surface",
        )),
        rx.cond(state.retired.length() > 0, rx.el.details(
            rx.el.summary(rx.text("Artık geçerli olmayan gözlemler (", state.retired.length(), ")",
                                  size="2", weight="medium", as_="span"), class_name="dd-summary"),
            rx.el.ul(rx.foreach(state.retired, retired_item), padding="0", margin="0.75rem 0 0",
                     display="flex", flex_direction="column", row_gap="0.6rem"),
            padding="1rem", border="1px solid var(--gray-a5)", border_radius="var(--radius-4)",
        )),
        direction="column", spacing="6",
    )


def page() -> rx.Component:
    """Profil sayfasını yükleme, hata, boş ve dolu durumlarıyla çizer."""
    state = ProfileState
    return page_container(
        page_header(
            "Seni nasıl tanıyorum",
            "Derslerini sana göre uyarlarken kullandığım her şey burada, dayandığı cevaplarınla birlikte.",
            eyebrow="Öğrenen profil", icon="user-round",
        ),
        access_bar(),
        rx.cond((state.profile_error != "") & (state.profile_status != "error"), alert(state.profile_error)),
        rx.match(
            state.profile_status,
            ("loading", rx.card(skeleton_lines(4), size="3")),
            ("locked", access_gate()),
            ("error", rx.flex(
                alert(state.profile_error),
                rx.button(rx.icon("refresh-cw", size=14), "Yeniden dene", variant="soft", width="fit-content",
                          on_click=state.load_profile),
                direction="column", spacing="3",
            )),
            ("empty", empty_state(
                "user-round", "Seni henüz tanımıyorum",
                "Bir kurs açıp derslerdeki quiz ve alıştırmaları çözdükçe neyi bildiğini, neyi karıştırdığını "
                "ve nasıl öğrenmeyi sevdiğini burada kanıtıyla göreceksin.",
                link_button("Yeni kurs oluştur", NEW_COURSE_PATH, icon="circle-plus"),
            )),
            profile_content(),
        ),
        width="52rem",
    )
