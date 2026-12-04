"""Öğrenme rotası görüşmesini, aşama önerisini ve onaylı rotanın zaman çizgisini gösterir.

Rota servisleri (`api/paths.py`) model işini arka plan iş parçacığında yürütür ve hemen
`running=True` döner. Sayfa bu yüzden her eylemden sonra `get_path` ile durumu izler.
Rota metinleri model çıktısıdır; yalnız düz metin olarak çizilir.
"""

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace

import reflex as rx
from fastapi import HTTPException
from pydantic import ValidationError

from dokuders.api import courses as course_service
from dokuders.api import paths as service
from dokuders.web.courses import (
    Choice,
    CourseState,
    StaleIdentity,
    access_bar,
    access_gate,
    call_service,
    delete_button,
    error_message,
    field_label,
    question_card,
)
from dokuders.web.curriculum import PageLink, document_url, page_link
from dokuders.web.ui import (
    NEW_COURSE_PATH,
    PATHS_PATH,
    alert,
    busy_line,
    chip,
    decision_bar,
    empty_state,
    link_button,
    page_container,
    page_header,
    section_title,
    skeleton_lines,
)

PATH_ROUTE = f"{PATHS_PATH}/[path_id]"
POLL_SECONDS = 1.5
# Bekleyen eylemin metni bellekte yoksa (sayfa yenilendi) yeniden deneme bu metni gönderir.
# Servis yeniden denemede kayıtlı eylemi çalıştırır ve gönderilen metni kullanmaz.
RETRY_PLACEHOLDER = "tekrar dene"
STATUS_LABELS = {
    "grilling": "Görüşme", "proposal": "Onay bekliyor", "active": "Sürüyor", "done": "Tamamlandı", "error": "Hata",
}


@dataclass
class StageView:
    """Öneri ve zaman çizgisinde bir aşamanın ekranda gösterilen alanlarını taşır.

    `state` öneride boştur; onaydan sonra `skipped`, `not_started`, `deleted`,
    `in_progress` ya da `done` olur. `ahead`, önceki atlanmayan aşamalardan biri bitmeden bu aşamanın
    başlatılabileceğini, yani sıra dışı başlatma uyarısının gösterileceğini belirtir.
    """

    index: int
    title: str
    source: str
    goal: str
    why_here: str
    focus: list[PageLink]
    skipped: bool
    skip_reason: str
    state: str
    course_href: str
    ahead: bool


@dataclass
class PathRow:
    """Rotalarım listesinde bir rotanın bağlantısını, başlığını ve ilerlemesini taşır."""

    id: int
    href: str
    title: str
    status: str
    label: str
    progress: str


def stage_views(stages: list[dict]) -> list[StageView]:
    """Servisin aşama sözlüklerini görünüm satırlarına çevirir ve sıra dışı durumu hesaplar.

    Args:
        stages: Öneri aşamaları ya da `get_path` aşamaları (`state`, `course_id` alanlarıyla).

    Returns:
        Aynı sırada görünüm satırları.
    """
    views, open_before = [], False
    for index, stage in enumerate(stages):
        state = stage.get("state", "")
        course_id = stage.get("course_id")
        views.append(StageView(
            index=index, title=stage["title"], source=stage["source_slug"], goal=stage["goal"],
            why_here=stage["why_here"],
            focus=[PageLink(item["title"], document_url(item["url"])) for item in stage["focus"]],
            skipped=bool(stage["skip"]), skip_reason=stage.get("skip_reason") or "", state=state,
            course_href=f"/kurs/{course_id}" if course_id else "", ahead=open_before,
        ))
        open_before = open_before or state in {"not_started", "in_progress"}
    return views


def path_row(item: dict) -> PathRow:
    """`list_paths` satırını liste görünümüne çevirir."""
    progress = f"{item['completed_stage_count']}/{item['stage_count']} aşama" if item["stage_count"] else ""
    return PathRow(item["id"], f"{PATHS_PATH}/{item['id']}", item["title"], item["status"],
                   STATUS_LABELS.get(item["status"], item["status"]), progress)


class PathState(CourseState):
    """Açık rotanın görüşme, öneri ve aşama durumunu tutar.

    Kimlik (`_identity`) kurs sayfalarıyla aynı sahip girişinden gelir. Alanlar kişiseldir;
    `CourseState._forget_identity` bu state'i sıfırlar ve `_path_visit` sayacını ileri
    alır, böylece eski kimlikle başlamış izleme ya da yükleme sonucunu atar.
    """

    _path_visit: int = 0
    _path_retry: dict = {}
    _path_text: str = ""
    path_id: int = 0
    path_view: str = "loading"
    path_running: bool = False
    path_busy: bool = False
    path_busy_text: str = ""
    path_progress: str = ""
    path_error: str = ""
    path_warning: str = ""
    path_message: str = ""
    path_can_retry: bool = False
    path_stalled: bool = False
    path_title: str = ""
    path_goal: str = ""
    q_number: int = 0
    q_text: str = ""
    q_why: str = ""
    q_options: list[Choice] = []
    q_retry: bool = False
    proposal_no: int = 0
    stages: list[StageView] = []
    path_rows: list[PathRow] = []
    rows_status: str = "loading"

    def _apply(self, step: dict):
        """`get_path` ve eylem yanıtlarını ekran alanlarına dağıtır.

        Çalışan iş yanıtı (`running=True`) soru ya da öneri taşımaz; önceki soru
        alanları kalır ama arayüz onları iş bitene kadar göstermez.
        """
        self.path_running = bool(step.get("running"))
        self.path_view = step["status"]
        self.path_progress = ""
        if self.path_running and not (step.get("question") or step.get("proposal")):
            progress = step.get("progress") or []
            self.path_progress = progress[-1]["text"] if progress else "Rota hazırlanıyor…"
        self.path_message = step.get("message") or ""
        self._path_retry = step.get("retry") or {}
        self.path_can_retry = bool(self._path_retry)
        if question := step.get("question"):
            self.q_number = question["number"]
            self.q_text = question["question"]
            self.q_why = question["why"]
            self.q_options = [
                Choice(option, f"{option} (Önerilen)" if index == question["suggested"] else option)
                for index, option in enumerate(question["options"])
            ]
            self.q_retry = False
        body = step.get("path") or step.get("proposal")
        if body:
            self.path_title = body["title"]
            self.path_goal = body["goal"]
            self.proposal_no = (step.get("proposal") or {}).get("proposal_number", 0)
            self.stages = stage_views(step["stages"] if step.get("path") else body["stages"])

    def _failed(self, error: Exception) -> str:
        """Bulunamayan rotayı ayrı görünüme alır, diğer hataların metnini döndürür.

        Servis sahipliği denetlenmemiş rotayı 404 ile, repo doğrudan `LookupError` ile bildirir.
        """
        if isinstance(error, LookupError) or (isinstance(error, HTTPException) and error.status_code == 404):
            self.path_view = "missing"
            return ""
        return super()._failed(error)

    async def _run(self, visit: int, identity, operation, **kwargs):
        """Servisi çağırır, sonucu yalnız aynı ziyaret ve kimlik hâlâ geçerliyse yazar.

        Returns:
            İş sürüyorsa izleme olayı, aksi halde `None`.
        """
        try:
            step = await asyncio.to_thread(call_service, identity, operation, **kwargs)
            async with self._fresh(identity):
                if visit != self._path_visit:
                    return None
                self._apply(step)
                return PathState.poll_path(self.path_id) if self.path_running else None
        except StaleIdentity:
            return None
        except Exception as error:
            async with self:
                if identity["version"] == self._identity_version and visit == self._path_visit:
                    self.path_error = self._failed(error)
                    if self.path_view == "loading":
                        self.path_view = "error"
                        self.path_stalled = bool(self.path_error)
            return None
        finally:
            async with self:
                if identity["version"] == self._identity_version and visit == self._path_visit:
                    self.path_busy = False
                    self.path_busy_text = ""

    def _on_path(self, path_id: int) -> bool:
        """Tarayıcıda hâlâ bu rotanın detay sayfası mı açık?

        Yayın öneki (`DOKUDERS_FRONTEND_PATH`) yolun başına eklenebildiği için sonek karşılaştırılır.
        Geç gelen yanıt ve yoklama başka sayfadayken yönlendirme ya da servis çağrısı yapmamalıdır.
        """
        return self.router.url.path.rstrip("/").endswith(f"{PATHS_PATH}/{path_id}")

    def _begin(self, text: str) -> bool:
        """Yeni eylemden önce meşgul durumunu açar; başka eylem sürüyorsa reddeder."""
        if self.path_busy or self.path_running:
            return False
        self.path_error = self.path_warning = ""
        self.path_busy = True
        self.path_busy_text = text
        return True

    @rx.event(background=True)
    async def load_path(self):
        """URL'deki rota kimliğini yükler; kimlik yoksa servis çağırmadan kilit kartı gösterir."""
        async with self:
            self._path_visit += 1
            visit = self._path_visit
            self.path_view = "loading"
            self.path_error = self.path_warning = self.path_message = ""
            self.path_busy = self.path_running = self.path_stalled = False
            self.stages, self.q_number = [], 0
            # Yarım rotanın adı gelmez; onay penceresi önceki rotanın adını göstermesin.
            self.path_title = ""
            raw = self.router.url.path.strip("/").split("/")[-1]
            if not (raw.isascii() and raw.isdigit() and len(raw) <= 10):
                self.path_view = "missing"
                return None
            self.path_id = int(raw)
            if not self._refresh_access():
                self.path_view = "locked"
                return None
            identity = self._identity()
        return await self._run(visit, identity, service.get_path, path_id=int(raw))

    @rx.event(background=True)
    async def answer(self, number: int, text: str | None):
        """Ekrandaki soru numarasıyla cevap verir; `None` son cevabı yeniden gönderir."""
        async with self:
            if self.path_view != "grilling" or number != self.q_number:
                return None
            text = self._path_text if text is None else text
            if not text.strip():
                self.path_warning = "Cevabını yaz."
                return None
            try:
                request = course_service.AnswerRequest(number=number, answer=text)
            except ValidationError as error:
                self.path_error = error_message(error)
                return None
            if not self._begin("Cevabın işleniyor…"):
                return None
            self._path_text = request.answer
            self.q_retry = True
            visit, identity, path_id = self._path_visit, self._identity(), self.path_id
        return await self._run(visit, identity, service.answer_path, path_id=path_id, answer=request.answer,
                               number=number)

    @rx.event(background=True)
    async def decide(self, number: int, decision: str, message: str = ""):
        """Görünen rota önerisini onaylar ya da yazılı değişiklik isteği gönderir."""
        async with self:
            if self.path_view != "proposal" or number != self.proposal_no:
                return None
            if decision == "reject" and not message.strip():
                self.path_warning = "Neyin değişmesini istediğini yaz."
                return None
            if not self._begin("Rota onaylanıyor…" if decision == "approve" else "Değişiklik isteğin işleniyor…"):
                return None
            self._path_text = message
            visit, identity, path_id = self._path_visit, self._identity(), self.path_id
        return await self._run(visit, identity, service.decide_path, path_id=path_id, decision=decision,
                               message=message or None, proposal_number=number)

    @rx.event(background=True)
    async def retry(self):
        """Yarıda kalan son cevabı ya da kararı servisin kayıtlı eylemiyle yeniden çalıştırır."""
        async with self:
            action = self._path_retry
            if self.path_view != "error" or not action or not self._begin("Son adım yeniden deneniyor…"):
                return None
            text = self._path_text or RETRY_PLACEHOLDER
            visit, identity, path_id = self._path_visit, self._identity(), self.path_id
        if action["type"] == "answer":
            return await self._run(visit, identity, service.answer_path, path_id=path_id, answer=text,
                                   number=action["number"])
        return await self._run(visit, identity, service.decide_path, path_id=path_id, decision=action["type"],
                               message=text, proposal_number=action["number"])

    @rx.event(background=True)
    async def start_stage(self, index: int, recreate: bool = False):
        """Aşamanın kursunu açar ya da mevcut kursu bulur ve ilgili kurs sayfasına geçer.

        Silinmiş kursun yerine yenisi yalnız `recreate` ile, yani onay penceresinden açılır.

        İlk görüşme adımı kurs servisinde eşzamanlı çalıştığı için bu çağrı sürebilir.
        Hazır kurs ders sayfasına, görüşmedeki kurs yeni kurs akışına açılır. Yanıt
        geldiğinde öğrenci aynı rotanın detayından ayrılmışsa (ör. profile geçtiyse)
        yanıt atılır; kurs kaydı açılmış olsa da başka sayfadan kursa yönlendirilmez.
        """
        async with self:
            if self.path_view not in {"active", "done"} or not self._begin("Aşamanın kursu açılıyor…"):
                return None
            visit, identity, path_id = self._path_visit, self._identity(), self.path_id
        try:
            step = await asyncio.to_thread(call_service, identity, service.start_stage, path_id=path_id, index=index,
                                           recreate=recreate)
        except Exception as error:
            async with self:
                if identity["version"] == self._identity_version and visit == self._path_visit:
                    self.path_error = self._failed(error)
                    self.path_busy = False
            return None
        async with self:
            if identity["version"] != self._identity_version or visit != self._path_visit:
                return None
            self.path_busy = False
            if not self._on_path(path_id):
                return None
            course_id = step["course_id"]
            if step.get("status") == "ready":
                return rx.redirect(f"/kurs/{course_id}")
            return rx.redirect(f"{NEW_COURSE_PATH}?course={course_id}")

    @rx.event(background=True)
    async def poll_path(self, path_id: int):
        """Arka plandaki rota işini sayfa, rota ve WebSocket bağlantısı etkin kaldıkça izler.

        Sayfa denetimi o an açık olan yolu değil `path_id`'nin detay yolunu esas alır:
        olay gecikip öğrenci başka sayfaya geçtikten sonra başlarsa hiç servis çağırmaz.
        Geçici `get_path` hatası izlemeyi durdurur ve `path_stalled` ile "Durumu yenile"
        düğmesini açar; düğme yalnız `load_path` (yani `get_path`) çağırır.
        """
        from dokuders.web.app import app

        async with self:
            if self.path_id != path_id or not self.path_running or not self._on_path(path_id):
                return
            visit = self._path_visit
            session = self.router.session

        def watching():
            """Aynı ziyaret, rota, sayfa ve özgün WebSocket bağlantısı sürüyor mu?"""
            namespace = app.event_namespace
            return (
                visit == self._path_visit and self.path_id == path_id and self._on_path(path_id)
                and namespace is not None and namespace.token_to_sid.get(session.client_token) == session.session_id
            )

        while True:
            await asyncio.sleep(POLL_SECONDS)
            async with self:
                if not watching() or not self.path_running:
                    return
                identity = self._identity()
            try:
                step = await asyncio.to_thread(call_service, identity, service.get_path, path_id=path_id)
            except Exception as error:
                async with self:
                    if watching():
                        self.path_error = self._failed(error)
                        self.path_running = False
                        self.path_stalled = bool(self.path_error)
                return
            async with self:
                if not watching() or identity["version"] != self._identity_version:
                    return
                self._apply(step)
                if not self.path_running:
                    return

    @rx.event
    async def delete_path(self, path_id: int):
        """Onay penceresinden gelen silme isteğini çalıştırır ve Rotalarım'a döner.

        Çalışan iş denetimini servis yapar; reddin nedeni bildirimde görünür.
        """
        try:
            await asyncio.to_thread(call_service, self._identity(), service.delete_path, path_id)
        except Exception as error:
            return rx.toast.error(error_message(error), duration=10000, close_button=True)
        self.path_rows = [row for row in self.path_rows if row.id != path_id]
        if self.router.url.path.rstrip("/").endswith(PATHS_PATH):
            self.rows_status = "ready" if self.path_rows else "empty"
            return None
        return rx.redirect(PATHS_PATH)

    @rx.event(background=True)
    async def load_list(self):
        """Öğrencinin rotalarını listeler; kimlik yoksa kilit kartı gösterir."""
        async with self:
            self._path_visit += 1
            visit = self._path_visit
            self.rows_status = "loading"
            self.path_error = ""
            if not self._refresh_access():
                self.rows_status = "locked"
                return
            identity = self._identity()
        try:
            rows = await asyncio.to_thread(call_service, identity, service.list_paths)
            async with self._fresh(identity):
                if visit == self._path_visit:
                    self.path_rows = [path_row(item) for item in rows]
                    self.rows_status = "ready" if rows else "empty"
        except StaleIdentity:
            return
        except Exception as error:
            async with self:
                if identity["version"] == self._identity_version and visit == self._path_visit:
                    self.path_error = self._failed(error)
                    self.rows_status = "error"


def state_badge(state) -> rx.Component:
    """Onaylı rotada aşamanın durumunu renkli rozetle gösterir."""
    return rx.match(
        state,
        ("done", rx.badge(rx.icon("check", size=12), "Tamamlandı", color_scheme="green", radius="full")),
        ("in_progress", rx.badge(rx.icon("loader", size=12), "Sürüyor", color_scheme="indigo", radius="full")),
        ("skipped", rx.badge("Atlandı", color_scheme="gray", radius="full")),
        ("not_started", rx.badge("Başlamadı", color_scheme="gray", variant="outline", radius="full")),
        ("deleted", rx.badge(rx.icon("trash-2", size=12), "Kurs silindi", color_scheme="amber", radius="full")),
        rx.fragment(),
    )


def recreate_stage_button(stage: rx.Var[StageView]) -> rx.Component:
    """Silinmiş aşama kursunun yerine yenisini açmadan önce onay ister."""
    return rx.alert_dialog.root(
        rx.alert_dialog.trigger(rx.button(
            rx.icon("rotate-ccw", size=14, aria_hidden="true"), "Yeniden oluştur", size="2", variant="soft",
            width="fit-content", disabled=PathState.path_busy,
        )),
        rx.alert_dialog.content(
            rx.alert_dialog.title("Yeni kurs oluşturulsun mu?"),
            rx.alert_dialog.description(
                "“", stage.title, "” aşamasının kursunu silmiştin. Silinen kurs geri gelmez; kısa görüşmeden "
                "başlayarak sıfırdan yeni bir kurs açılır.", size="2",
            ),
            rx.flex(
                rx.alert_dialog.cancel(rx.button("Vazgeç", variant="soft", color_scheme="gray")),
                rx.alert_dialog.action(rx.button("Yeni kurs oluştur",
                                                 on_click=PathState.start_stage(stage.index, True))),
                spacing="3", justify="end", margin_top="1rem",
            ),
            max_width="26rem",
        ),
    )


def stage_action(stage: rx.Var[StageView]) -> rx.Component:
    """Aşamanın durumuna göre Başlat, Yeniden oluştur, Devam et ya da Kursa git eylemini çizer."""
    busy = PathState.path_busy
    return rx.match(
        stage.state,
        ("not_started", rx.flex(
            rx.button(rx.icon("play", size=14), "Başlat", size="2", width="fit-content", disabled=busy,
                      on_click=PathState.start_stage(stage.index, False)),
            rx.cond(stage.ahead, rx.text(
                rx.icon("triangle-alert", size=12, aria_hidden="true"),
                " Önceki aşamalar bitmeden başlıyorsun; önerilen sıra yukarıdan aşağıya.",
                size="1", color="var(--amber-11)",
            )),
            direction="column", spacing="2",
        )),
        ("deleted", recreate_stage_button(stage)),
        ("in_progress", rx.button(rx.icon("arrow-right", size=14), "Devam et", size="2", variant="soft",
                                  width="fit-content", disabled=busy, on_click=PathState.start_stage(stage.index, False))),
        ("done", link_button("Kursa git", stage.course_href, trailing="arrow-right", size="2", variant="soft",
                             color_scheme="green", width="fit-content")),
        rx.fragment(),
    )


def stage_card(stage: rx.Var[StageView], timeline: bool) -> rx.Component:
    """Aşamanın sırasını, kaynağını, hedefini, odak sayfalarını ve gerekçesini gösterir.

    Atlanan aşama soluk çizilir ve gerekçesi yazılır. `timeline` onaylı rotada
    durum rozetini ve eylem düğmesini ekler.
    """
    return rx.el.li(rx.card(
        rx.flex(
            rx.center(stage.index + 1, class_name="dd-step-dot",
                      background=rx.cond(stage.skipped, "var(--gray-a3)", "var(--accent-a3)"),
                      color=rx.cond(stage.skipped, "var(--gray-11)", "var(--accent-11)")),
            rx.flex(
                rx.flex(
                    rx.heading(stage.title, as_="h3", size="4"),
                    chip(stage.source, icon="book-open"),
                    state_badge(stage.state) if timeline else rx.cond(
                        stage.skipped, rx.badge("Atlanacak", color_scheme="gray", radius="full")),
                    spacing="2", align="center", wrap="wrap",
                ),
                rx.text(stage.goal, size="2"),
                rx.text(rx.text("Neden bu sırada: ", as_="span", weight="medium"), stage.why_here,
                        size="2", color_scheme="gray"),
                rx.cond(stage.skipped, rx.flex(
                    rx.icon("skip-forward", size=14, aria_hidden="true", flex_shrink="0", margin_top="0.2rem"),
                    rx.text(stage.skip_reason, size="2"),
                    spacing="2", color="var(--gray-11)",
                )),
                rx.cond(stage.focus.length() > 0, rx.flex(rx.foreach(stage.focus, page_link), spacing="2", wrap="wrap")),
                stage_action(stage) if timeline else rx.fragment(),
                direction="column", spacing="2", flex="1", min_width="0",
            ),
            spacing="3",
        ),
        size="2", width="100%", opacity=rx.cond(stage.skipped, "0.65", "1"),
    ))


def stage_list(timeline: bool) -> rx.Component:
    """Aşamaları sıralı liste olarak çizer."""
    return rx.el.ol(
        rx.foreach(PathState.stages, lambda stage: stage_card(stage, timeline)),
        style={"listStyle": "none", "margin": 0, "padding": 0, "display": "grid", "gap": "0.75rem"},
        aria_label="Rota aşamaları",
    )


def path_tracker() -> rx.Component:
    """Görüşme → öneri → rota ilerlemesini ve arka plan işinin son satırını gösterir."""
    state = PathState
    current = rx.match(state.path_view, ("grilling", 1), ("proposal", 2), ("active", 3), ("done", 3), 0).to(int)
    steps = [("message-circle-question", "Görüşme"), ("list-checks", "Öneri"), ("route", "Rota")]
    return rx.card(
        rx.flex(
            rx.flex(
                *[
                    rx.flex(
                        rx.icon(rx.cond(current > number, "check", icon), size=14, aria_hidden="true"),
                        rx.text(label, size="2", weight=rx.cond(current == number, "bold", "regular")),
                        spacing="1", align="center",
                        color=rx.cond(current >= number, "var(--accent-11)", "var(--gray-11)"),
                        aria_current=rx.cond(current == number, "step", "false"),
                    )
                    for number, (icon, label) in enumerate(steps, start=1)
                ],
                spacing="4", wrap="wrap",
            ),
            rx.cond(
                state.path_running | (state.path_progress != ""),
                rx.flex(
                    rx.cond(state.path_running, rx.spinner(size="2"), rx.icon("activity", size=14,
                                                                             color="var(--gray-a9)")),
                    rx.text(rx.cond(state.path_progress != "", state.path_progress, "Rota ajanı çalışıyor"),
                            size="2", color_scheme="gray"),
                    spacing="2", align="center", role="status", padding_top="0.75rem",
                    border_top="1px solid var(--gray-a4)",
                ),
            ),
            direction="column", spacing="3",
        ),
        size="2",
    )


def decision_panel() -> rx.Component:
    """Rota önerisinin değişiklik isteğini kartta, onayını ekranın altındaki sabit çubukta gösterir."""
    state = PathState
    return rx.fragment(
        rx.card(
            rx.form(
                rx.flex(
                    field_label("Neyin değişmesini istersin?", "path-feedback"),
                    rx.text_area(id="path-feedback", name="feedback", max_length=2000, rows="3"),
                    rx.button(rx.icon("pencil", size=14), "Değişiklik iste", type="submit", variant="soft",
                              disabled=state.path_busy, width="fit-content"),
                    direction="column", spacing="2",
                ),
                key=state.proposal_no.to_string(),
                on_submit=lambda form: state.decide(state.proposal_no, "reject", form.to(dict[str, str])["feedback"]),
            ),
            size="3",
        ),
        decision_bar(
            "Bu rotayla devam edelim mi?",
            "Onaydan sonra her aşamayı sen başlatırsın; her aşama kendi kısa görüşmesiyle kurs olur.",
            rx.button(rx.icon("check", size=18), "Onayla", size="3", flex_shrink="0", disabled=state.path_busy,
                      on_click=state.decide(state.proposal_no, "approve", "")),
        ),
    )


def path_heading(badge) -> rx.Component:
    """Rotanın başlığını, hedefini ve üstteki rozeti gösterir."""
    return rx.flex(
        badge,
        rx.heading(PathState.path_title, as_="h2", size="7"),
        rx.flex(
            rx.icon("target", size=16, color="var(--accent-11)", aria_hidden="true", flex_shrink="0",
                    margin_top="0.2rem"),
            rx.text(PathState.path_goal, size="3", color_scheme="gray"),
            spacing="2",
        ),
        direction="column", spacing="2",
    )


def grilling_view() -> rx.Component:
    """Görüşmede bekleyen soruyu ya da çalışan ajanı gösterir."""
    state = PathState
    return rx.cond(
        ~state.path_running & (state.q_number > 0),
        question_card(
            view=_question_fields(),
            answer=lambda number, text: state.answer(number, text),
            label="Rota görüşmesi · en çok 3 soru",
        ),
        rx.card(skeleton_lines(3), size="3"),
    )


def _question_fields():
    """Soru kartının okuduğu rota alanlarını kurs kartıyla aynı adlarla verir."""
    state = PathState
    return SimpleNamespace(number=state.q_number, question=state.q_text, why=state.q_why, options=state.q_options,
                           busy=state.path_busy, retry=state.q_retry)


def error_view() -> rx.Component:
    """Tamamlanamayan rota adımını ve varsa yeniden deneme düğmesini gösterir."""
    state = PathState
    return rx.card(rx.flex(
        alert(rx.cond(state.path_message != "", state.path_message, "Rota görüşmesi tamamlanamadı.")),
        rx.cond(
            state.path_can_retry,
            rx.button(rx.icon("rotate-ccw", size=14), "Yeniden dene", on_click=state.retry,
                      disabled=state.path_busy, width="fit-content"),
            link_button("Yeni rota başlat", NEW_COURSE_PATH, icon="circle-plus", variant="soft", width="fit-content"),
        ),
        direction="column", spacing="3",
    ), size="2")


def delete_path_button(path_id, title) -> rx.Component:
    """Rota için silme düğmesi ve onay penceresi."""
    return delete_button(
        "Rotayı sil", title,
        "Rota ve görüşmesi silinir. Bu işlem geri alınamaz. Bu rotadan açtığın kurslar silinmez, bağımsız kurs olarak "
        "Kurslarım'da kalır. Öğrenme günlüğün ve profilin de kalır.",
        PathState.delete_path(path_id),
    )


def path_page() -> rx.Component:
    """Tek rotanın görüşme, öneri, zaman çizgisi, boş ve hata durumlarını sunar."""
    state = PathState
    flow = rx.flex(
        path_tracker(),
        rx.match(
            state.path_view,
            ("grilling", grilling_view()),
            ("proposal", rx.flex(
                path_heading(rx.badge("Öneri ", state.proposal_no, radius="full", size="2", width="fit-content")),
                section_title("Aşamalar", "route",
                              rx.badge(state.stages.length(), " aşama", radius="full", color_scheme="gray")),
                stage_list(False),
                decision_panel(),
                direction="column", spacing="5",
            )),
            ("active", "done", rx.flex(
                path_heading(rx.badge(rx.icon("route", size=12), "Öğrenme rotası", radius="full", size="2",
                                      width="fit-content")),
                rx.cond(state.path_view == "done", alert("Rotadaki bütün aşamalar tamamlandı.", tone="green",
                                                         icon="party-popper", role="status")),
                section_title("Zaman çizgisi", "route"),
                stage_list(True),
                direction="column", spacing="5",
            )),
            ("error", error_view()),
            rx.fragment(),
        ),
        direction="column", spacing="5", width="100%",
    )
    return page_container(
        access_bar(),
        rx.cond(state.path_busy, busy_line(state.path_busy_text)),
        rx.cond(state.path_warning != "", alert(state.path_warning, tone="amber", icon="triangle-alert")),
        rx.cond(state.path_error != "", alert(state.path_error)),
        rx.cond(state.path_stalled, rx.button(
            rx.icon("refresh-cw", size=14), "Durumu yenile", variant="soft", width="fit-content",
            on_click=state.load_path,
        )),
        rx.match(
            state.path_view,
            ("loading", rx.card(skeleton_lines(4), size="3")),
            ("locked", access_gate()),
            ("missing", empty_state(
                "map", "Rota bulunamadı", "Bu rota yok ya da başka bir oturuma ait.",
                link_button("Yeni rota başlat", NEW_COURSE_PATH, icon="circle-plus"),
            )),
            flow,
        ),
        rx.flex(
            rx.link(rx.flex(rx.icon("list", size=14), "Rotalarım", spacing="1", align="center"),
                    href=PATHS_PATH, size="2"),
            rx.match(
                state.path_view,
                ("loading", "locked", "missing", rx.fragment()),
                delete_path_button(state.path_id, rx.cond(state.path_title != "", state.path_title, "Yeni rota")),
            ),
            justify="between", align="center",
        ),
        width="52rem",
    )


def path_row_card(row: rx.Var[PathRow]) -> rx.Component:
    """Rotalarım listesinde tek rotanın bağlantılı kartı ve silme düğmesi."""
    card = rx.link(
        rx.card(
            rx.flex(
                rx.icon("route", size=18, color="var(--accent-11)", aria_hidden="true", flex_shrink="0"),
                rx.text(row.title, weight="medium", size="3", flex="1", min_width="0"),
                rx.cond(row.progress != "", rx.text(row.progress, size="1", color_scheme="gray")),
                rx.badge(row.label, radius="full",
                         color_scheme=rx.match(row.status, ("done", "green"), ("error", "red"), ("active", "indigo"),
                                               "gray")),
                spacing="3", align="center", wrap="wrap",
            ),
            size="2", class_name="dd-lift",
        ),
        href=row.href, aria_label=row.title, underline="none", color="inherit", flex="1", min_width="0",
    )
    return rx.flex(card, delete_path_button(row.id, row.title), spacing="3", align="center", key=row.id)


def list_page() -> rx.Component:
    """Öğrencinin rotalarını basit bir liste olarak gösterir."""
    state = PathState
    return page_container(
        page_header("Rotalarım", "Birden çok araç ya da geniş hedef için açtığın aşamalı yollar."),
        access_bar(),
        rx.cond(state.path_error != "", alert(state.path_error)),
        rx.match(
            state.rows_status,
            ("loading", rx.card(skeleton_lines(3), size="3")),
            ("locked", access_gate()),
            ("empty", empty_state(
                "route", "Henüz rotan yok", "Yeni kurs sayfasında “Öğrenme rotası”nı seçerek ilk rotanı aç.",
                link_button("Rota başlat", NEW_COURSE_PATH, icon="circle-plus"),
            )),
            ("error", rx.fragment()),
            rx.flex(rx.foreach(state.path_rows, path_row_card), direction="column", spacing="2"),
        ),
        width="48rem",
    )
