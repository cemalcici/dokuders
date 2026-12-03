"""Yeni kurs sayfasında öğrenciyle görüşür ve müfredat onayını yönetir."""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace

import reflex as rx
from fastapi import HTTPException
from pydantic import ValidationError

from dokuders.api import courses as service
from dokuders.api import paths as path_service
from dokuders.api.background import MAX_PDF_BYTES, MAX_TEXT_CHARS, validate_pdf, validate_text
from dokuders.api.learner import resolve_learner, start_visitor_session, verify_owner_key
from dokuders.config import ALLOWED_LLMS, LLM_PRICES
from dokuders.learners import BackgroundRole, BackgroundSummary
from dokuders.lessons.schemas import CoveredTopic, GlossaryEntry, MissingTopic
from dokuders.web.curriculum import (
    DeferredTopic, ModuleView, PageLink, coverage_report, deferred_section, deferred_topics, document_url, glossary_table,
    module_card,
)
from dokuders.web.ui import (
    NEW_COURSE_PATH, PATHS_PATH, PROFILE_PATH, SHOWCASE_PATH, alert, busy_line, chip, empty_state, link_button, page_container, page_header,
    section_title, skeleton_lines,
)

COURSE_PATH = NEW_COURSE_PATH
# Arka uçtaki `resolve_learner` ile aynı biçim; yanlış anahtar sunucuya gitmeden reddedilir.
OPENROUTER_KEY = re.compile(r"sk-or-v1-[A-Za-z0-9_-]{1,200}")
# Erişimi olan durumlar: ziyaretçi anahtarı, doğrulanmış sahip, yerelde kimliksiz sahip.
ACCESS_OK = ("visitor", "owner", "local")
AUTO_SOURCE = "auto"
PDF_UPLOAD = "ozgecmis"
WORKING = {"designing", "ingesting"}
# `api/courses.model_errors` OpenRouter'ın 401'ini bu metinle döndürür; anahtar reddi buradan ayırt edilir.
KEY_REJECTED = "OpenRouter anahtarı geçersiz."
# Sunucudaki ziyaretçi temizliği 7 gün kullanılmayan veriyi siler; çerez de aynı süre yaşar.
SESSION_MAX_AGE = 7 * 24 * 60 * 60
# Kimlik değişince boşaltılan kişisel kurs alanları; model, kaynak listesi ve erişim alanları kalır.
PERSONAL_FIELDS = (
    "course_id", "claims", "warning", "error", "step_message", "is_design", "poll_failed", "busy", "busy_text",
    "status", "question_number", "question", "why", "options", "can_retry_answer", "saved_answer", "progress",
    "proposal_number", "covered", "missing", "scope_notes", "title", "modules", "deferred", "glossary",
    "_pending_answer",
)


def session_cookie_path() -> str:
    """Oturum çerezinin yazıldığı yolu verir; kaldırma aynı yolla yapılmazsa çerez kalır."""
    return os.getenv("DOKUDERS_FRONTEND_PATH") or "/"


class StaleIdentity(Exception):
    """Kimlik değiştikten sonra dönen eski işlemin sonucunu sessizce atmak için kullanılır."""


@dataclass
class Choice:
    """Bir seçim değerini ve kullanıcıya gösterilecek etiketini taşır."""

    value: str
    label: str


def claim_lines(summary: BackgroundSummary) -> list[str]:
    """Doğrulanmamış mesleki beyanları özet sırasıyla biçimlendirir."""
    lines = [summary.headline]
    for item in [*summary.roles, *summary.claimed_skills]:
        parts = [item.title if isinstance(item, BackgroundRole) else item.name]
        if item.years is not None:
            parts.append(f"{item.years:g} yıl")
        if not isinstance(item, BackgroundRole) and item.level:
            parts.append(item.level)
        lines.append(" · ".join(parts))
    if summary.tools:
        lines.append("Araçlar · " + ", ".join(summary.tools))
    if summary.languages:
        lines.append("Diller · " + ", ".join(summary.languages))
    return lines


def error_message(error: Exception) -> str:
    """İşlem hatasını hassas girdi ve bağlantı ayrıntıları olmadan gösterir."""
    if isinstance(error, HTTPException) and isinstance(error.detail, str):
        return error.detail
    if isinstance(error, ValidationError):
        return "Alanları kontrol et ve tekrar dene."
    return "İşlem tamamlanamadı. Biraz sonra tekrar dene."


def call_service(identity, operation, *args, **kwargs):
    """Kilit altında alınan kimlik bilgileriyle servis işlemini çalıştırır.

    `version` alanı yalnız arayüzün kimlik sürümüdür; servise gitmez.
    """
    credentials = {name: value for name, value in identity.items() if name != "version"}
    return operation(*args, ctx=resolve_learner(**credentials), **kwargs)


class CourseState(rx.State):
    """Kursun tarayıcıda gösterilen adımını ve sunucuya özel bağlamını tutar."""

    # Reflex bu çerezi JavaScript ile okur ve yazar, bu yüzden HttpOnly desteklemez.
    session_token: str = rx.Cookie(
        name="dokuders_session", path=session_cookie_path(),
        secure=os.getenv("DOKUDERS_SECURE_COOKIE") == "1", same_site="lax", max_age=SESSION_MAX_AGE,
    )
    _openrouter_key: str = ""
    _owner_key: str = ""
    _poll_generation: int = 0
    _pending_answer: str = ""
    # Her kimlik değişiminde artar; eski kimlikle başlamış işlemlerin sonucu state'e yazılmaz.
    _identity_version: int = 0

    # Tarayıcının bildiği tek erişim bilgisi bu etikettir; anahtarların kendisi backend-only kalır.
    # "" henüz denetlenmedi, "none" kimlik yok, "expired" oturum çerezi var ama anahtar bellekte yok,
    # "visitor" BYOK anahtarı bellekte, "owner" sahip anahtarı doğrulandı, "local" yerel sahip modu.
    access: str = ""
    access_error: str = ""
    access_notice: str = ""
    delete_error: str = ""

    course_id: int = 0
    model: str = ALLOWED_LLMS[0]
    # Yeni kurs formundaki seçim: "course" tek kurs, "path" öğrenme rotası. Kişisel veri değildir.
    mode: str = "course"
    sources: list[Choice] = []
    claims: list[str] = []
    busy: bool = False
    busy_text: str = ""
    status: str = "form"
    warning: str = ""
    error: str = ""
    step_message: str = ""
    is_design: bool = False
    poll_failed: bool = False

    question_number: int = 0
    question: str = ""
    why: str = ""
    options: list[Choice] = []
    can_retry_answer: bool = False
    saved_answer: str = ""

    progress: str = ""
    proposal_number: int = 0
    covered: list[CoveredTopic] = []
    missing: list[MissingTopic] = []
    scope_notes: str = ""
    title: str = ""
    modules: list[ModuleView] = []
    deferred: list[DeferredTopic] = []
    glossary: list[GlossaryEntry] = []

    def _identity(self):
        """Servis çağrısı için oturum, anahtar ve modelin anlık değerlerini alır."""
        return {
            "session": self.session_token or None, "visitor_key": self._openrouter_key or None,
            "model": self.model, "supplied_owner_key": self._owner_key or None, "version": self._identity_version,
        }

    @asynccontextmanager
    async def _fresh(self, identity):
        """State kilidini alır; kimlik işlem başladıktan sonra değiştiyse `StaleIdentity` fırlatır.

        Arka plan işlemleri sonucu bu blokta yazar. Çıkış, anahtar değişimi ya da veri silme
        sürüm sayacını artırdığı için eski kimliğin geç dönen sonucu yeni kimliğin ekranına düşmez.
        """
        async with self:
            if identity["version"] != self._identity_version:
                raise StaleIdentity
            yield

    async def _forget_identity(self):
        """Kimlik değişiminde kurs, ders ve profil state'lerinin kişisel alanlarını birlikte boşaltır.

        Sürüm sayacı artar; ders ziyaret sayacı, profil istek sayacı ve tasarım izleme
        nesli de sıfırlanmak yerine ilerletilir. Böylece süren işlemler kendi korumalarıyla
        sonuçlarını atar ve sıfırlanan sayaç eski bir numarayla yeniden çakışmaz.
        `async with self` içinde çağrılır; alt state'ler döngüyü önlemek için içeride içe aktarılır.
        """
        from dokuders.web.learning import LearningState
        from dokuders.web.paths import PathState
        from dokuders.web.profile import ProfileState

        self._identity_version += 1
        self._poll_generation += 1
        for name in PERSONAL_FIELDS:
            setattr(self, name, CourseState.__fields__[name].default_value())
        learning = await self.get_state(LearningState)
        visit = learning._visit
        learning.reset()
        learning._visit = visit + 1
        profile = await self.get_state(ProfileState)
        request = profile._profile_request
        profile.reset()
        profile._profile_request = request + 1
        path = await self.get_state(PathState)
        path_visit = path._path_visit
        path.reset()
        path._path_visit = path_visit + 1

    def _failed(self, error: Exception) -> str:
        """Hata metnini döndürür; OpenRouter anahtarı reddettiyse anahtarı bellekten bırakır.

        Oturum çerezi ve şifreli veriler kalır; erişim "expired" olur ve sayfalar anahtar
        formunu reddin nedeniyle gösterir. `async with self` içinde çağrılır.
        """
        message = error_message(error)
        if message == KEY_REJECTED and isinstance(error, HTTPException) and error.status_code == 401 \
                and self._openrouter_key:
            self._openrouter_key = ""
            self._refresh_access()
            self.access_error = "OpenRouter anahtarını reddetti. Anahtarı kontrol edip yeniden gir."
        return message

    def _refresh_access(self):
        """Bellekteki anahtarlardan ve çerezden erişim etiketini yeniden hesaplar.

        Sıra `resolve_learner` ile aynıdır: sahip anahtarı her şeyin önündedir; oturum çerezi
        varsa kişi ziyaretçidir ve anahtarı bellekte olmalıdır. Reflex state'i süreç belleğinde
        ve sekmeye bağlı durduğu için yeni sekme ya da sunucu yeniden başlaması anahtarı düşürür;
        çerez kaldığı için bu durum "expired" olarak ayrılır ve kullanıcıdan anahtar yeniden istenir.
        Önceki sayfadan kalan erişim hatası ve bildirimi de burada temizlenir.

        Ziyaretçi anahtarıyla gelen her açılışta çerez aynı değerle yeniden yazılır: Reflex
        alanı değişmiş sayıp tarayıcıya gönderir, tarayıcı `max_age`'i baştan başlatır.
        Böylece çerez, sunucunun 7 günlük kullanılmama temizliğiyle aynı pencerede yaşar.
        """
        self.access_error = self.access_notice = self.delete_error = ""
        if self._owner_key:
            self.access = "owner"
        elif self.session_token:
            self.access = "visitor" if self._openrouter_key else "expired"
            if self.access == "visitor":
                self.session_token = self.session_token
        else:
            self.access = "local" if os.getenv("DOKUDERS_LOCAL_OWNER") == "1" else "none"
        return self.access in ACCESS_OK

    @rx.event
    def check_access(self):
        """Yalnız erişim etiketine ihtiyaç duyan sayfalar için açılışta etiketi tazeler."""
        self._refresh_access()

    @rx.event
    async def save_visitor_key(self, form: dict[str, str]):
        """BYOK anahtarını yalnız backend-only alana alır, gerekirse oturum çerezini açar.

        Anahtar biçimi sunucuya çağrı yapmadan denetlenir; geçerliliğini ilk model
        çağrısında OpenRouter söyler. Anahtar formdan alınır, frontend state'ine, çereze
        veya URL'e hiç yazılmaz. Seçilen model aynı formda gelir. Kimlik değiştiği için
        önceki kişisel state boşaltılır ve bulunulan sayfa yeni anahtarla yeniden yüklenir.
        """
        self.access_error = self.access_notice = ""
        key = (form.get("openrouter_key") or "").strip()
        if not OPENROUTER_KEY.fullmatch(key):
            self.access_error = "Anahtar “sk-or-v1-” ile başlamalı. OpenRouter panelindeki anahtarı kopyala."
            return
        if form.get("model") in ALLOWED_LLMS:
            self.model = form["model"]
        await self._forget_identity()
        if not self.session_token:
            self.session_token = start_visitor_session()
        self._openrouter_key = key
        self._refresh_access()
        return self._page_reload()

    def _page_reload(self):
        """Anahtar girildikten sonra bulunulan sayfanın verisini yeniden yükleyen olayı seçer.

        Kurs, ders ve profil sayfaları kimlik yokken servis çağırmadan kapı gösterir; anahtar
        gelince aynı sayfa yeniden yüklenmelidir. Alt state'ler bu modülü içe aktardığı için
        döngüyü önlemek üzere içeride içe aktarılır.
        """
        from dokuders.web.learning import LearningState
        from dokuders.web.paths import PathState
        from dokuders.web.profile import ProfileState

        parts = self.router.url.path.strip("/").split("/")
        if parts[-1:] == ["sahip"]:
            return None
        if "kurs" in parts:
            return LearningState.load_learning
        if "rota" in parts:
            return PathState.load_path if parts[-1] != "rota" else PathState.load_list
        if parts[-1:] == ["profil"]:
            return ProfileState.load_profile
        return CourseState.load(False)

    @rx.event
    async def forget_key(self):
        """Bellekteki BYOK anahtarını ve ekrandaki kişisel veriyi bırakır.

        Şifreli veriler çerezle birlikte sunucuda yerinde kalır; aynı anahtar yeniden
        girilince geri yüklenir.
        """
        await self._forget_identity()
        self._openrouter_key = ""
        self._refresh_access()
        self.access_notice = "Anahtar bu oturumdan silindi."
        return self._page_reload()

    @rx.event
    async def owner_login(self, form: dict[str, str]):
        """Sahip anahtarını sabit zamanlı doğrular, doğruysa yalnız bellekte tutar.

        Yanlış anahtarda hangi kısmın tuttuğunu söylemeyen genel bir mesaj gösterilir.
        Çok sayıda yanlış deneme `verify_owner_key` içinde 429 ile sınırlanır. Başarılı
        girişte önceki kimliğin kişisel state'i boşaltılır.
        """
        self.access_error = self.access_notice = ""
        key = form.get("owner_key") or ""
        try:
            ok = bool(key) and len(key) <= 512 and verify_owner_key(key)
        except HTTPException as error:
            self.access_error = error_message(error)
            return
        if not ok:
            self.access_error = "Anahtar doğrulanamadı."
            return
        await self._forget_identity()
        self._owner_key = key
        self._refresh_access()

    @rx.event
    async def owner_logout(self):
        """Sahip anahtarını ve sahibin ekrandaki kişisel verisini bellekten bırakır."""
        await self._forget_identity()
        self._owner_key = ""
        self._refresh_access()
        self.access_notice = "Sahip oturumu kapatıldı."
        return self._page_reload()

    @rx.event(background=True)
    async def delete_my_data(self):
        """Ziyaretçinin kurslarını, olaylarını ve profilini siler, anahtarı ve çerezi bırakır.

        Silme servisi kimliği anahtarla çözdüğü için anahtar bellekte olmalıdır. Başarıdan
        sonra üç kişisel state boşaltılır, çerez aynı `path` ile tarayıcıdan kaldırılır; aynı
        tarayıcı sonraki girişte yeni bir oturum alır. Servis hata verirse oturum, anahtar
        ve çerez korunur, hata erişim çubuğunda eylemin yanında gösterilir.
        """
        async with self:
            if self.busy or self.access != "visitor":
                return None
            self._clear_alerts()
            self.access_error = self.access_notice = self.delete_error = ""
            identity = self._identity()
            self._set_busy("Verilerin siliniyor…")
        try:
            await asyncio.to_thread(call_service, identity, service.delete_learner)
        except Exception as error:
            async with self:
                self.delete_error = self._failed(error)
                self.busy = False
                self.busy_text = ""
            return None
        async with self:
            await self._forget_identity()
            self._openrouter_key = ""
            self.session_token = ""
            self._refresh_access()
            self.access_notice = "Verilerin silindi."
            return [rx.remove_cookie("dokuders_session", {"path": session_cookie_path()}),
                    self._page_reload()]

    def _set_busy(self, text: str):
        """İşlem başlamadan önce meşgul göstergesini hazırlar."""
        self.busy = True
        self.busy_text = text

    @asynccontextmanager
    async def _busy_work(self, identity):
        """İşlem bitince meşgul göstergesini kaldırır ve varsa hatayı gösterir.

        Kimlik işlem sürerken değiştiyse (`StaleIdentity` ya da sürüm farkı) ne hata ne de
        meşgul durumu yazılır: kimlik değişimi bunları zaten sıfırladı ve yeni kimliğin
        başlattığı işlem olabilir.
        """
        failure = None
        try:
            yield
        except StaleIdentity:
            return
        except Exception as error:
            failure = error
        async with self:
            if identity["version"] != self._identity_version:
                return
            if failure is not None:
                self.error = self._failed(failure)
            self.busy = False
            self.busy_text = ""

    def _clear_alerts(self):
        """Yeni işlemden önce önceki uyarı ve hatayı kaldırır."""
        self.warning = self.error = ""

    def _show_step(self, step: dict, *, design: bool = False):
        """Servis adımını arayüzün gösterdiği alanlara aktarır."""
        self.status = step["status"]
        self.is_design = design
        self.step_message = step.get("message") or step.get("error") or ""
        self.saved_answer = step.get("answer") or ""
        if self.status == "question":
            question = step["question"]
            self.question_number = question["number"]
            self.question = question["question"]
            self.why = question["why"]
            self.options = [
                Choice(option, f"{option} (Önerilen)" if index == question["suggested"] else option)
                for index, option in enumerate(question["options"])
            ]
        self.can_retry_answer = False
        self._pending_answer = ""
        progress = step.get("progress", [])
        self.progress = progress[-1]["text"] if progress else ""
        if self.status in {"proposal", "ready"}:
            content = step["curriculum"] if self.status == "proposal" else step["course_tree"]
            report = (step if self.status == "proposal" else content).get("scope_report") or {}
            titles = {page["url"]: page["title"] for topic in report.get("covered", []) for page in topic["pages"]}
            self.proposal_number = step.get("proposal_number", 0)
            self.title = content.get("title", "")
            self.covered = [CoveredTopic.model_validate(topic) for topic in report.get("covered", [])]
            self.missing = [MissingTopic.model_validate(topic) for topic in report.get("missing", [])]
            self.scope_notes = report.get("notes", "")
            self.modules = [
                ModuleView(
                    module["title"], module["summary"],
                    [f'{lesson["title"]} · {lesson["objective"]}' if lesson.get("objective") else lesson["title"]
                     for lesson in module["lessons"]],
                    [PageLink(titles.get(url, url), document_url(url)) for url in dict.fromkeys(module["page_urls"])],
                    module.get("ingested_at") is not None,
                ) for module in content["modules"]
            ]
            self.deferred = deferred_topics(content)
            self.glossary = [
                GlossaryEntry(
                    term=entry["term"], explanation=entry["explanation"],
                    source_url=document_url(entry["source_url"]) or None,
                )
                for entry in content["glossary"]
            ]

    @rx.event(background=True)
    async def load(self, navigation: bool):
        """URL'deki kursu veya kaynakları yükler, sayfa geçişinde süren işlemi bekler."""
        while True:
            async with self:
                if not self.busy:
                    self._clear_alerts()
                    self.poll_failed = False
                    saved = self.router.url.query_parameters.get("course", "")
                    course_id = int(saved) if saved.isascii() and saved.isdigit() and len(saved) <= 10 else 0
                    self._poll_generation += 1
                    if course_id != self.course_id:
                        self._show_step({"status": "loading" if course_id else "form"})
                    self.course_id = course_id
                    # Erişim yokken kurs çağrısı 401 verirdi; sayfa onun yerine anahtar formunu gösterir.
                    if not self._refresh_access() and course_id:
                        return None
                    identity = self._identity()
                    self._set_busy("Kurs yükleniyor…" if course_id else "Kaynaklar yükleniyor…")
                    break
                if not navigation:
                    return None
            await asyncio.sleep(0.1)

        async with self._busy_work(identity):
            try:
                if not course_id:
                    sources = await asyncio.to_thread(service.list_sources)
                    async with self._fresh(identity):
                        self.sources = [Choice(source["slug"], source["name"]) for source in sources]
                        self.status = "form"
                    return None
                step = await asyncio.to_thread(call_service, identity, service.course_step, course_id)
                design = step["status"] == "designing"
                if design:
                    step = await asyncio.to_thread(call_service, identity, service.get_design, course_id)
                async with self._fresh(identity):
                    return self._after_step(step, design=design)
            except Exception:
                async with self._fresh(identity):
                    self.poll_failed = True
                raise
        return None

    @rx.event
    def select_model(self, model: str):
        """Sonraki kurs ve özgeçmiş işlemlerinde seçili modeli kullanır."""
        if model in ALLOWED_LLMS:
            self.model = model

    @rx.event
    def select_mode(self, mode: str):
        """Formun tek kurs mu öğrenme rotası mı açacağını seçer; bilinmeyen değeri yok sayar."""
        if mode in {"course", "path"}:
            self.mode = mode

    @rx.event(background=True)
    async def start(self, form: dict[str, str]):
        """Hedef ve kaynakla ilk kurs adımını açıp kimliği URL'ye yazar.

        Öğrenme rotası seçiliyse kaynak alanı yok sayılır: rota görüşmesi arka planda
        başlar ve sayfa rota ekranına geçer; aşama kaynaklarını rota ajanı seçer.
        """
        async with self:
            if self.busy or self.course_id:
                return None
            self._clear_alerts()
            goal = form.get("goal", "")
            if not goal.strip():
                self.warning = "Önce ne öğrenmek istediğini yaz."
                return None
            source = form.get("source", AUTO_SOURCE)
            path_mode = self.mode == "path"
            identity = self._identity()
            url = self.router.url
            self._set_busy("Rota görüşmesi açılıyor…" if path_mode else "Ajan düşünüyor…")

        async with self._busy_work(identity):
            if path_mode:
                step = await asyncio.to_thread(call_service, identity, path_service.start_path, goal=goal)
                async with self._fresh(identity):
                    return rx.redirect(f"{PATHS_PATH}/{step['path_id']}")
            request = service.CourseRequest(goal=goal, source_slug=None if source == AUTO_SOURCE else source)
            step = await asyncio.to_thread(call_service, identity, service.start_course, request)
            async with self._fresh(identity):
                self.course_id = step["course_id"]
                self._show_step(step)
                if self.router.url == url:
                    return rx.redirect(f"{COURSE_PATH}?course={self.course_id}", replace=True)

    @rx.event(background=True)
    async def submit_answer(self, course_id: int, number: int, answer: str | None):
        """Ekrandaki soru numarasıyla cevap verir ve yeniden denemeye izin verir."""
        async with self:
            if self.busy or course_id != self.course_id or self.status != "question" or number != self.question_number:
                return None
            self._clear_alerts()
            if answer is None:
                answer = self._pending_answer
            if not answer.strip():
                self.warning = "Cevabını yaz."
                return None
            try:
                request = service.AnswerRequest(number=number, answer=answer)
            except ValidationError as error:
                self.error = error_message(error)
                return None
            self._pending_answer = request.answer
            identity = self._identity()
            self._set_busy("Cevabın işleniyor…")

        async with self._busy_work(identity):
            try:
                step = await asyncio.to_thread(call_service, identity, service.course_step, course_id, answer=request)
                async with self._fresh(identity):
                    return self._after_step(step)
            except Exception:
                async with self._fresh(identity):
                    self.can_retry_answer = bool(self._pending_answer)
                raise

    def _after_step(self, step: dict, *, design: bool = False):
        """İşlemden sonraki adımı açar ve gereken durumlarda izlemeyi başlatır."""
        self.poll_failed = False
        self._show_step(step, design=design or step["status"] in WORKING)
        if self.status in WORKING:
            return CourseState.poll_design(self.course_id)
        return None

    @rx.event(background=True)
    async def recover(self):
        """Kaydedilen cevaptan devam eder veya başarısız kurs adımını yeniden başlatır."""
        async with self:
            if self.busy or not self.course_id or self.status not in {"resuming", "expired", "error"}:
                return None
            self._clear_alerts()
            course_id, design = self.course_id, self.is_design
            identity = self._identity()
            resume = self.status == "resuming"
            operation = service.course_step if resume else (
                service.restart_design if design else service.restart_grilling
            )
            self._set_busy("Ajan düşünüyor…")

        async with self._busy_work(identity):
            kwargs = {"resume": True} if resume else {}
            step = await asyncio.to_thread(call_service, identity, operation, course_id, **kwargs)
            async with self._fresh(identity):
                return self._after_step(step, design=design)

    @rx.event(background=True)
    async def decide(self, course_id: int, number: int, decision: str, message: str = ""):
        """Görünen öneriyi onaylar veya yazılı düzeltme isteği gönderir."""
        async with self:
            if self.busy or self.course_id != course_id or self.status != "proposal" or self.proposal_number != number:
                return None
            self._clear_alerts()
            if decision == "reject" and not message.strip():
                self.warning = "Neyin değişmesini istediğini yaz."
                return None
            identity = self._identity()
            self._set_busy("Ajan düşünüyor…")

        async with self._busy_work(identity):
            request = service.DecisionRequest(decision=decision, message=message or None, proposal_number=number)
            step = await asyncio.to_thread(call_service, identity, service.decide, course_id, request)
            async with self._fresh(identity):
                return self._after_step(step, design=True)

    @rx.event(background=True)
    async def poll_design(self, course_id: int):
        """Tasarım durumunu sekme ve kurs etkin kaldığı sürece WebSocket'e aktarır."""
        from dokuders.web.app import app

        async with self:
            if self.course_id != course_id or self.status not in WORKING:
                return
            self._poll_generation += 1
            generation = self._poll_generation
            session = self.router.session
            route = self.router.url.path.rstrip("/")

        def watching():
            """Kurs, sayfa ve özgün WebSocket bağlantısının hâlâ etkinliğini denetler."""
            namespace = app.event_namespace
            return (
                generation == self._poll_generation and self.course_id == course_id
                and self.router.url.path.rstrip("/") == route
                and namespace is not None and namespace.token_to_sid.get(session.client_token) == session.session_id
            )

        while True:
            async with self:
                if not watching() or self.status not in WORKING:
                    return
                identity = self._identity()

            try:
                step = await asyncio.to_thread(call_service, identity, service.get_design, course_id)
            except Exception as error:
                async with self:
                    if watching():
                        self.error = self._failed(error)
                        self.poll_failed = True
                return
            async with self:
                if not watching():
                    return
                self._show_step(step, design=True)
                if self.status not in WORKING:
                    return
            await asyncio.sleep(1.5)

    @rx.event(background=True)
    async def import_text(self, form: dict[str, str]):
        """Yapıştırılan özgeçmişi state'e almadan beyan servisine iletir."""
        async with self:
            if self.busy:
                return
            self._clear_alerts()
            raw = form.get("background", "")
            if not raw.strip():
                self.warning = "Bir PDF yükle veya özgeçmiş metnini yapıştır."
                return
            identity = self._identity()
            self._set_busy("Özgeçmiş okunuyor…")

        async with self._busy_work(identity):
            summary = await asyncio.to_thread(call_service, identity, service.import_background, raw=validate_text(raw))
            async with self._fresh(identity):
                self.claims = claim_lines(summary)

    @rx.event(background=True)
    async def import_pdf(self, chunks: rx.UploadChunkIterator):
        """PDF'yi geçici dosya açmadan sınırlar ve yalnız beyan özetini gösterir."""
        async with self:
            if self.busy:
                return
            self._clear_alerts()
            identity = self._identity()
            self._set_busy("Özgeçmiş okunuyor…")

        async with self._busy_work(identity):
            data = bytearray()
            # shortcut: Reflex _upload gövde sınırı sunmuyor. F14'te nginx 3 MB, bu işleyici PDF için 2 MB uygular.
            async for chunk in chunks:
                if len(data) + len(chunk.data) > MAX_PDF_BYTES:
                    raise HTTPException(413, "PDF en fazla 2 MB olabilir.")
                if chunk.offset != len(data):
                    raise HTTPException(400, "Tek bir PDF dosyası gönder.")
                data.extend(chunk.data)
            raw = validate_pdf(bytes(data))
            summary = await asyncio.to_thread(call_service, identity, service.import_background, raw=raw)
            async with self._fresh(identity):
                self.claims = claim_lines(summary)


def field_label(text: str, html_for: str, hint: str | None = None) -> rx.Component:
    """Form alanı için görünür etiket ve isteğe bağlı kısa açıklama."""
    return rx.flex(
        rx.el.label(rx.text(text, size="2", weight="medium"), html_for=html_for),
        rx.text(hint, size="1", color_scheme="gray") if hint else rx.fragment(),
        justify="between", align="baseline", spacing="2", wrap="wrap",
    )


def background_form() -> rx.Component:
    """İsteğe bağlı yükleme ve metin formlarını, varsa beyan özetiyle gösterir."""
    return rx.accordion.root(
        rx.accordion.item(
            header=rx.flex(rx.icon("file-user", size=16, aria_hidden="true"),
                           "Özgeçmişini ekle (isteğe bağlı)", spacing="2", align="center"),
            content=rx.flex(
                rx.text("Beyanların grilling'i kısaltmak için kullanılır, doğrulanmış bilgi sayılmaz.",
                        size="2", color_scheme="gray"),
                rx.upload(
                    rx.flex(
                        rx.icon("upload", size=20, color="var(--accent-11)", aria_hidden="true"),
                        rx.button("PDF seç", type="button", variant="outline", size="2", disabled=CourseState.busy),
                        rx.text("veya dosyayı buraya bırak", size="1", color_scheme="gray"),
                        rx.text("PDF · En fazla 2 MB ve 20 sayfa", size="1", color_scheme="gray"),
                        direction="column", align="center", spacing="1",
                    ),
                    id=PDF_UPLOAD, accept={"application/pdf": [".pdf"]}, max_files=1,
                    max_size=MAX_PDF_BYTES, multiple=False, disabled=CourseState.busy,
                    border="1px dashed var(--gray-a7)", border_radius="var(--radius-3)", padding="1.25rem",
                    background="var(--gray-a2)",
                ),
                rx.flex(
                    rx.foreach(rx.selected_files(PDF_UPLOAD), lambda name: chip(name, icon="file")),
                    rx.button(
                        rx.icon("scan-text", size=14), "PDF’den beyanları çıkar", type="button", variant="soft",
                        on_click=CourseState.import_pdf(rx.upload_files_chunk(upload_id=PDF_UPLOAD)),
                        disabled=CourseState.busy | (rx.selected_files(PDF_UPLOAD).length() == 0),
                    ),
                    spacing="3", align="center", wrap="wrap",
                ),
                rx.form(
                    rx.flex(
                        field_label("Veya özgeçmişini yapıştır", "background"),
                        rx.text_area(id="background", name="background", max_length=MAX_TEXT_CHARS, rows="4"),
                        rx.button("Metinden beyanları çıkar", type="submit", variant="soft", disabled=CourseState.busy,
                                  width="fit-content"),
                        direction="column", spacing="2",
                    ),
                    on_submit=CourseState.import_text, width="100%",
                ),
                rx.cond(
                    CourseState.claims.length() > 0,
                    rx.callout.root(
                        rx.callout.icon(rx.icon("user-round-search", size=16)),
                        rx.flex(
                            rx.text("Beyan (doğrulanmadı)", weight="bold", size="2"),
                            rx.foreach(CourseState.claims, lambda claim: rx.text(claim, size="2")),
                            direction="column", spacing="1",
                        ),
                        color_scheme="gray", variant="surface",
                    ),
                ),
                direction="column", spacing="3",
            ),
            value="cv",
        ),
        collapsible=True, type="single", width="100%", variant="ghost",
    )


def mode_choice() -> rx.Component:
    """Tek kurs ile öğrenme rotası arasındaki seçimi kısa açıklamalı kartlarla gösterir."""
    def option(value: str, icon: str, title: str, text: str) -> rx.Component:
        """Başlığı ve tek satırlık açıklamasıyla bir seçim kartı."""
        return rx.radio_cards.item(
            rx.flex(
                rx.icon(icon, size=18, color="var(--accent-11)", aria_hidden="true", flex_shrink="0"),
                rx.flex(rx.text(title, weight="bold", size="2"), rx.text(text, size="1", color_scheme="gray"),
                        direction="column", spacing="1"),
                spacing="3", align="start", width="100%",
            ),
            value=value,
        )

    return rx.flex(
        rx.text("Ne oluşturalım?", size="2", weight="medium", id="mode-label"),
        rx.radio_cards.root(
            option("course", "graduation-cap", "Tek kurs", "Tek doküman kaynağında, tek konuda bir kurs."),
            option("path", "route", "Öğrenme rotası", "Birden çok araç ya da geniş hedef için aşamalı yol."),
            value=CourseState.mode, on_value_change=CourseState.select_mode,
            columns=rx.breakpoints(initial="1", sm="2"), aria_labelledby="mode-label", width="100%",
        ),
        direction="column", spacing="2",
    )


def course_form() -> rx.Component:
    """Hedefi, belge kaynağını ve modeli seçerek yeni kurs ya da öğrenme rotası başlatır."""
    path_mode = CourseState.mode == "path"
    return rx.form(
        rx.flex(
            mode_choice(),
            field_label("Ne öğrenmek istiyorsun?", "goal"),
            rx.text_area(
                id="goal", name="goal", rows="4", max_length=2000, size="3",
                placeholder=rx.cond(
                    path_mode, "Örneğin, dbt'yi biliyorum; dbt'yi Spark üzerinde çalıştırmak istiyorum.",
                    "Örneğin, PySpark ile birim testi yazmayı öğrenmek istiyorum.",
                ),
            ),
            rx.flex(
                field_label("Doküman kaynağı", "source", "İsteğe bağlı"),
                rx.select.root(
                    rx.select.trigger(id="source", width="100%"),
                    rx.select.content(
                        rx.select.item("Otomatik seç", value=AUTO_SOURCE),
                        rx.foreach(CourseState.sources,
                                   lambda source: rx.select.item(source.label, value=source.value)),
                    ),
                    name="source", default_value=AUTO_SOURCE,
                ),
                direction="column", spacing="2", display=rx.cond(path_mode, "none", "flex"),
            ),
            rx.button(rx.icon(rx.cond(path_mode, "route", "sparkles"), size=16),
                      rx.cond(path_mode, "Rotayı başlat", "Başlat"), type="submit", size="3",
                      disabled=CourseState.busy, loading=CourseState.busy),
            direction="column", spacing="4",
        ),
        on_submit=CourseState.start, width="100%",
    )


def model_label(model: str) -> str:
    """Model adını, biliniyorsa 1M token başına giriş/çıkış fiyatıyla yazar."""
    price = LLM_PRICES.get(model)
    return f"{model} · ${price[0]:.2f} / ${price[1]:.2f}" if price else model


def model_select(field_id: str = "model") -> rx.Component:
    """İzinli LLM'leri fiyatlarıyla seçtirir; seçim formda `model` adıyla da gönderilir."""
    return rx.flex(
        field_label("Model", field_id, "Fiyat: 1M token giriş / çıkış, USD"),
        rx.select.root(
            rx.select.trigger(id=field_id, width="100%"),
            rx.select.content(*[rx.select.item(model_label(model), value=model) for model in ALLOWED_LLMS]),
            name="model", value=CourseState.model, on_change=CourseState.select_model,
        ),
        direction="column", spacing="2",
    )


# rxconfig'teki `redis_token_expiration` ile aynı; Reflex bellek yöneticisi bu sürede state'i bırakır.
IDLE_MINUTES = 30
PRIVACY_POINTS = [
    ("lock", "Kurs içeriğin, cevapların ve profilin tarayıcındaki oturum anahtarıyla şifreli saklanır. "
             "Sitenin sahibi bunları okuyamaz."),
    ("key-round", "OpenRouter anahtarın ve tarayıcındaki oturum anahtarı sunucuda yalnız bellekte durur; diske ve "
                  "loglara yazılmaz, OpenRouter anahtarı çereze de yazılmaz. Sayfa açıkken bellekte kalırlar, "
                  f"{IDLE_MINUTES} dakika işlem yapmazsan bellekten bırakılırlar."),
    ("timer", "7 gün kullanmadığın veriler kendiliğinden silinir. İstediğin an “Verilerimi sil” ile hepsini silebilirsin."),
]


def privacy_note() -> rx.Component:
    """Ziyaretçiye verisinin ve anahtarının nasıl tutulduğunu kısa maddelerle anlatır."""
    return rx.flex(
        *[
            rx.flex(
                rx.icon(icon, size=15, color="var(--accent-11)", aria_hidden="true", flex_shrink="0",
                        margin_top="0.2rem"),
                rx.text(text, size="2", color_scheme="gray"),
                spacing="2",
            )
            for icon, text in PRIVACY_POINTS
        ],
        direction="column", spacing="2", padding="0.9rem 1rem", border_radius="var(--radius-3)",
        background="var(--gray-a2)", border="1px solid var(--gray-a4)", role="note", aria_label="Gizlilik",
    )


def byok_form() -> rx.Component:
    """OpenRouter anahtarını ve modeli alan form; anahtar alanı kontrolsüzdür, state'e bağlanmaz."""
    return rx.form(
        rx.flex(
            rx.flex(
                field_label("OpenRouter anahtarın", "openrouter_key"),
                rx.input(
                    id="openrouter_key", name="openrouter_key", type="password", auto_complete="off",
                    spell_check=False, placeholder="sk-or-v1-…", max_length=220, size="3", required=True,
                    aria_describedby="openrouter-key-hint",
                ),
                rx.text(
                    "Anahtarını ",
                    rx.link("openrouter.ai/keys", href="https://openrouter.ai/keys", is_external=True,
                            rel="noopener noreferrer"),
                    " adresinden oluşturabilirsin; harcama sınırı koyman önerilir.",
                    id="openrouter-key-hint", size="1", color_scheme="gray",
                ),
                direction="column", spacing="2",
            ),
            model_select("byok-model"),
            rx.cond(CourseState.access_error, alert(CourseState.access_error)),
            rx.button(rx.icon("key-round", size=16), "Anahtarla devam et", type="submit", size="3",
                      width="fit-content"),
            direction="column", spacing="4",
        ),
        on_submit=CourseState.save_visitor_key,
        reset_on_submit=True, width="100%",
    )


def byok_card() -> rx.Component:
    """Kendi kursunu açmak isteyen ziyaretçiye anahtar formunu ve gizlilik notunu gösterir.

    Oturum çerezi varken anahtar bellekte yoksa (yeni sekme, yenileme sonrası state kaybı,
    sunucu yeniden başlaması) neden yeniden istendiği açıkça söylenir.
    """
    return rx.card(
        rx.flex(
            rx.flex(
                rx.center(rx.icon("key-round", size=20, aria_hidden="true"), width="2.75rem", height="2.75rem",
                          border_radius="var(--radius-3)", background="var(--accent-a3)", color="var(--accent-11)",
                          flex_shrink="0"),
                rx.flex(
                    rx.heading(rx.cond(CourseState.access == "expired", "Anahtarını yeniden gir",
                                       "Kendi anahtarınla kurs oluştur"), as_="h2", size="5"),
                    rx.text(
                        rx.cond(
                            CourseState.access == "expired",
                            "Anahtarın bu oturumun belleğinde artık yok (uzun süre işlem yapılmadı, yeni sekme "
                            "açıldı, anahtar reddedildi ya da sunucu yeniden başladı). Kurslarına dönmek için "
                            "anahtarını yeniden gir.",
                            "Model çağrıları senin OpenRouter hesabından ödenir. Kayıt ya da giriş yok.",
                        ),
                        size="2", color_scheme="gray",
                    ),
                    direction="column", spacing="1",
                ),
                spacing="3", align="start",
            ),
            byok_form(),
            privacy_note(),
            direction="column", spacing="5",
        ),
        size="3", width="100%",
    )


def access_gate() -> rx.Component:
    """Erişimi olmayan kişiye 401 yerine vitrin ve anahtar seçeneklerini sunar."""
    return rx.flex(
        rx.card(
            rx.flex(
                rx.flex(
                    rx.icon("library", size=18, color="var(--accent-11)", aria_hidden="true"),
                    rx.text("Bu sayfa kişisel", weight="bold", size="3"),
                    spacing="2", align="center",
                ),
                rx.text("Kurslar ve profil yalnız onları açan kişiye görünür. Hazır örnek kursu herkes gezebilir.",
                        size="2", color_scheme="gray"),
                link_button("Örnek kursu gez", SHOWCASE_PATH, icon="library", variant="soft", width="fit-content"),
                direction="column", spacing="3",
            ),
            size="2",
        ),
        byok_card(),
        direction="column", spacing="4", width="100%",
    )


def access_bar() -> rx.Component:
    """Ziyaretçi ya da sahip girişliyken durumu ve anahtarı bırakma, veri silme eylemlerini gösterir."""
    state = CourseState
    return rx.fragment(
        rx.cond(state.access_notice, alert(state.access_notice, tone="green", icon="circle-check", role="status")),
        rx.match(
            state.access,
            ("visitor", rx.card(
                rx.flex(
                    rx.flex(
                        rx.icon("key-round", size=16, color="var(--accent-11)", aria_hidden="true"),
                        rx.text("Kendi anahtarınla çalışıyorsun", size="2", weight="medium"),
                        rx.badge("anahtar girildi ••••", radius="full", color_scheme="gray", variant="soft"),
                        spacing="2", align="center", wrap="wrap",
                    ),
                    rx.flex(
                        rx.button(rx.icon("key-round", size=14), "Anahtarı unut", size="1", variant="soft",
                                  color_scheme="gray", on_click=state.forget_key, disabled=state.busy),
                        rx.alert_dialog.root(
                            rx.alert_dialog.trigger(rx.button(rx.icon("trash-2", size=14), "Verilerimi sil", size="1",
                                                              variant="soft", color_scheme="red",
                                                              disabled=state.busy)),
                            rx.alert_dialog.content(
                                rx.alert_dialog.title("Bütün verilerin silinsin mi?"),
                                rx.alert_dialog.description(
                                    "Kursların, derslerin, cevapların ve profilin kalıcı olarak silinir. Bu geri alınamaz.",
                                    size="2",
                                ),
                                rx.flex(
                                    rx.alert_dialog.cancel(rx.button("Vazgeç", variant="soft", color_scheme="gray")),
                                    rx.alert_dialog.action(rx.button("Sil", color_scheme="red",
                                                                     on_click=state.delete_my_data)),
                                    spacing="3", justify="end", margin_top="1rem",
                                ),
                                max_width="26rem",
                            ),
                        ),
                        spacing="2", wrap="wrap",
                    ),
                    rx.cond(state.delete_error, rx.box(alert(state.delete_error), width="100%")),
                    justify="between", align="center", spacing="3", wrap="wrap",
                ),
                size="1",
            )),
            ("owner", rx.card(
                rx.flex(
                    rx.flex(
                        rx.icon("shield-check", size=16, color="var(--accent-11)", aria_hidden="true"),
                        rx.text("Sahip olarak girdin", size="2", weight="medium"),
                        spacing="2", align="center",
                    ),
                    rx.button(rx.icon("log-out", size=14), "Çıkış", size="1", variant="soft", color_scheme="gray",
                              on_click=state.owner_logout),
                    justify="between", align="center", spacing="3", wrap="wrap",
                ),
                size="1",
            )),
            rx.fragment(),
        ),
    )


def start_view() -> rx.Component:
    """Kurs formundan önce model seçimini ve özgeçmiş ekleme seçeneğini gösterir."""
    return rx.card(
        rx.flex(
            model_select(),
            rx.box(background_form(), border="1px solid var(--gray-a5)", border_radius="var(--radius-3)"),
            rx.separator(size="4"),
            course_form(),
            direction="column", spacing="4",
        ),
        size="3", width="100%",
    )


STAGES = [
    ("message-circle-question", "Görüşme"),
    ("pencil-ruler", "Tasarım"),
    ("list-checks", "Onay"),
    ("download", "Belgeler"),
    ("graduation-cap", "Hazır"),
]


def stage_index() -> rx.Var[int]:
    """Kurs durumunu aşama numarasına çevirir; hata, kaldığı aşamada gösterilir."""
    state = CourseState
    return rx.match(
        state.status,
        ("question", 1), ("resuming", 1), ("designing", 2), ("proposal", 3), ("ingesting", 4), ("ready", 6),
        ("loading", 0),
        rx.cond(state.is_design, 2, 1),
    ).to(int)


def stage_step(number: int, icon: str, label: str, current) -> rx.Component:
    """Aşama çizelgesinde tek adımı tamamlandı, etkin veya bekliyor olarak çizer."""
    failed = (CourseState.status == "error") | (CourseState.status == "expired")
    active = current == number
    done = current > number
    return rx.flex(
        rx.center(
            rx.cond(done, rx.icon("check", size=14), rx.cond(active & failed, rx.icon("x", size=14),
                                                            rx.icon(icon, size=14))),
            class_name="dd-step-dot",
            background=rx.cond(done, "var(--accent-9)", rx.cond(active, rx.cond(failed, "var(--red-9)",
                                                                                 "var(--accent-a4)"), "var(--gray-a3)")),
            color=rx.cond(done | (active & failed), "white", rx.cond(active, "var(--accent-11)", "var(--gray-11)")),
        ),
        rx.text(label, size="2", weight=rx.cond(active, "bold", "regular"),
                color=rx.cond(active | done, "var(--gray-12)", "var(--gray-11)")),
        spacing="2", align="center", class_name=rx.cond(active & ~failed, "dd-step-active", ""),
        aria_current=rx.cond(active, "step", "false"),
    )


def stage_tracker() -> rx.Component:
    """Kursun aşamalarını ve son ilerleme satırını canlı gösterir."""
    state = CourseState
    current = stage_index()
    working = (state.status == "designing") | (state.status == "ingesting")
    steps = []
    for number, (icon, label) in enumerate(STAGES, start=1):
        if number > 1:
            steps.append(rx.el.li(
                aria_hidden="true", flex="1", min_width="1rem", height="2px", border_radius="2px",
                background=rx.cond(current > number - 1, "var(--accent-9)", "var(--gray-a5)"),
                display=rx.breakpoints(initial="none", sm="block"),
            ))
        steps.append(rx.el.li(stage_step(number, icon, label, current)))
    return rx.card(
        rx.flex(
            rx.el.ol(
                *steps,
                style={"display": "flex", "flexWrap": "wrap", "alignItems": "center", "gap": "0.6rem 0.75rem",
                       "listStyle": "none", "margin": 0, "padding": 0},
                aria_label="Kurs aşamaları",
            ),
            rx.cond(
                (state.progress != "") | working,
                rx.flex(
                    rx.cond(working, rx.spinner(size="2"), rx.icon("activity", size=14, color="var(--gray-a9)")),
                    rx.text(
                        rx.cond(state.progress, state.progress,
                                rx.cond(state.status == "designing", "Kurs tasarlanıyor", "Belgeler yükleniyor")),
                        size="2", color_scheme="gray",
                    ),
                    spacing="2", align="center", role="status", padding_top="0.75rem",
                    border_top="1px solid var(--gray-a4)",
                ),
            ),
            direction="column", spacing="3",
        ),
        size="2",
    )


def question_card(view=None, answer=None, label: str = "Tanışma görüşmesi") -> rx.Component:
    """Numaralı soruyu, gerekçesini ve cevap seçeneklerini gösterir.

    Kurs ve rota görüşmesi aynı kartı kullanır. `view` soru alanlarını (`number`,
    `question`, `why`, `options`, `busy`, `retry`) taşır; `answer(number, text)` olay
    üretir, `text=None` kayıtlı cevabı yeniden gönderir. Varsayılan kurs görüşmesidir.
    """
    if view is None:
        view = SimpleNamespace(
            number=CourseState.question_number, question=CourseState.question, why=CourseState.why,
            options=CourseState.options, busy=CourseState.busy, retry=CourseState.can_retry_answer,
        )
        answer = lambda number, text: CourseState.submit_answer(CourseState.course_id, number, text)  # noqa: E731
    return rx.card(
        rx.flex(
            rx.flex(
                rx.badge(rx.icon("message-circle-question", size=12), "Soru ", view.number, size="2", radius="full"),
                rx.text(label, size="1", color_scheme="gray"),
                spacing="2", align="center",
            ),
            rx.heading(view.question, as_="h2", size="6", line_height="1.3"),
            rx.flex(
                rx.icon("lightbulb", size=14, color="var(--gray-a9)", aria_hidden="true", flex_shrink="0",
                        margin_top="0.2rem"),
                rx.text(view.why, size="2", color_scheme="gray"),
                spacing="2",
            ),
            rx.flex(
                rx.foreach(
                    view.options,
                    lambda option: rx.button(
                        rx.icon(rx.cond(option.label != option.value, "star", "circle"), size=16, aria_hidden="true",
                                flex_shrink="0"),
                        rx.text(option.value, as_="span", flex="1", size="3"),
                        rx.cond(option.label != option.value,
                                rx.badge("Önerilen", radius="full", variant="solid", flex_shrink="0")),
                        variant=rx.cond(option.label != option.value, "soft", "surface"), size="3",
                        color_scheme=rx.cond(option.label != option.value, "teal", "gray"),
                        class_name="dd-option", data_suggested=rx.cond(option.label != option.value, "true", "false"),
                        disabled=view.busy,
                        on_click=answer(view.number, option.value),
                    ),
                ),
                direction="column", spacing="2",
            ),
            rx.cond(
                view.retry,
                rx.button(
                    rx.icon("rotate-ccw", size=14), "Cevabı yeniden gönder", variant="outline",
                    disabled=view.busy, width="fit-content", on_click=answer(view.number, None),
                ),
            ),
            rx.form(
                rx.flex(
                    field_label("Başka", "other", "Kendi cevabını yaz"),
                    rx.flex(
                        rx.input(id="other", name="other", max_length=500, size="3", flex="1", min_width="12rem"),
                        rx.button(rx.icon("send", size=14), "Cevabı gönder", type="submit", size="3",
                                  disabled=view.busy),
                        spacing="2", wrap="wrap",
                    ),
                    direction="column", spacing="2",
                ),
                key=view.number.to_string(),
                on_submit=lambda form: answer(view.number, form.to(dict[str, str])["other"]),
            ),
            direction="column", spacing="4",
        ),
        size="3", width="100%",
    )


def decision_panel() -> rx.Component:
    """Onay ve değişiklik isteğini öne çıkan bir kartta toplar."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.heading("Bu müfredatla devam edelim mi?", as_="h2", size="5"),
                rx.text("Onaydan sonra yalnız onaylanan modüllerin sayfaları yüklenir.", size="2",
                        color_scheme="gray"),
                direction="column", spacing="1",
            ),
            rx.button(
                rx.icon("check", size=18), "Onayla", size="3", width="fit-content", disabled=CourseState.busy,
                on_click=CourseState.decide(CourseState.course_id, CourseState.proposal_number, "approve", ""),
            ),
            rx.separator(size="4"),
            rx.form(
                rx.flex(
                    field_label("Neyin değişmesini istersin?", "feedback"),
                    rx.text_area(id="feedback", name="feedback", max_length=2000, rows="3"),
                    rx.button(rx.icon("pencil", size=14), "Değişiklik iste", type="submit", variant="soft",
                              disabled=CourseState.busy, width="fit-content"),
                    direction="column", spacing="2",
                ),
                key=CourseState.proposal_number.to_string(),
                on_submit=lambda form: CourseState.decide(
                    CourseState.course_id, CourseState.proposal_number, "reject", form.to(dict[str, str])["feedback"],
                ),
            ),
            direction="column", spacing="4",
        ),
        size="3", border="2px solid var(--accent-a7)",
    )


def proposal_view() -> rx.Component:
    """Kapsamı ve müfredatı gösterir, öneri numarasıyla karar alır."""
    return rx.flex(
        rx.flex(
            rx.badge("Öneri ", CourseState.proposal_number, radius="full", size="2", width="fit-content"),
            rx.cond(CourseState.title != "", rx.heading(CourseState.title, as_="h2", size="7")),
            direction="column", spacing="2",
        ),
        rx.cond(CourseState.step_message, alert(CourseState.step_message, tone="amber", icon="info", role="status")),
        coverage_report(CourseState.covered, CourseState.missing, CourseState.scope_notes),
        section_title("Müfredat", "list-tree",
                      rx.badge(CourseState.modules.length(), " modül", radius="full", color_scheme="gray")),
        rx.foreach(CourseState.modules, module_card),
        deferred_section(CourseState.deferred),
        glossary_table(CourseState.glossary),
        decision_panel(),
        direction="column", spacing="5", width="100%",
    )


def ready_view() -> rx.Component:
    """Onaylanan ve belgeleri yüklenen kursu gösterir."""
    state = CourseState
    return rx.flex(
        rx.callout.root(
            rx.callout.icon(rx.icon("party-popper", size=18)),
            rx.flex(
                rx.flex(rx.text(state.title, weight="bold", size="4"), rx.badge("Hazır", color_scheme="green"),
                        spacing="2", align="center", wrap="wrap"),
                rx.text("Dersler sen açtıkça dokümandan yazılır.", size="2"),
                link_button("Kursa git", f"/kurs/{state.course_id}", trailing="arrow-right", size="3",
                            color_scheme="green", width="fit-content"),
                direction="column", spacing="2",
            ),
            color_scheme="green", variant="surface", size="3",
        ),
        rx.foreach(state.modules, module_card),
        deferred_section(state.deferred),
        glossary_table(state.glossary),
        direction="column", spacing="4", width="100%",
    )


def active_course() -> rx.Component:
    """Görüşmenin, ilerlemenin veya hazır kursun geçerli görünümünü seçer."""
    state = CourseState
    return rx.flex(
        stage_tracker(),
        rx.match(
            state.status,
            ("question", question_card()),
            ("proposal", proposal_view()),
            ("ready", ready_view()),
            ("resuming", empty_state(
                "history", "Görüşme yarıda kaldı", "Kaydedilen cevabınla kaldığın yerden devam edebilirsin.",
                rx.cond(state.saved_answer, rx.blockquote(state.saved_answer, size="2")),
                rx.button(rx.icon("play", size=14), "Görüşmeye devam et", on_click=state.recover,
                          disabled=state.busy),
            )),
            ("error", "expired", rx.card(rx.flex(
                alert(state.step_message),
                rx.button(
                    rx.icon("rotate-ccw", size=14),
                    rx.cond(state.is_design, "Yeniden başlat", "Görüşmeyi yeniden başlat"),
                    on_click=state.recover, disabled=state.busy, width="fit-content",
                ),
                direction="column", spacing="3",
            ), size="2")),
            ("designing", "ingesting", rx.card(skeleton_lines(4), size="3")),
            rx.fragment(),
        ),
        rx.link(rx.flex(rx.icon("plus", size=14), "Başka bir kurs başlat", spacing="1", align="center"),
                href=COURSE_PATH, size="2", width="fit-content"),
        direction="column", spacing="5", width="100%",
    )


def page() -> rx.Component:
    """Yeni kurs sayfasını doğrulanmamış beyanlar ve canlı ilerlemeyle sunar."""
    return page_container(
        page_header(
            "Yeni kurs",
            "Hedefini yaz; kısa bir görüşme, kapsam raporu ve senin onayınla dokümandan kurs hazırlanır.",
            "Kurs oluştur", "sparkles",
        ),
        rx.cond(CourseState.busy, busy_line(CourseState.busy_text)),
        rx.cond(CourseState.warning, alert(CourseState.warning, tone="amber", icon="triangle-alert")),
        rx.cond(CourseState.error, alert(CourseState.error)),
        rx.cond(
            CourseState.poll_failed,
            rx.button(
                rx.icon("refresh-cw", size=14), "Yeniden sorgula", variant="soft", width="fit-content",
                on_click=CourseState.load(False), disabled=CourseState.busy,
            ),
        ),
        access_bar(),
        rx.match(
            CourseState.access,
            ("", rx.card(skeleton_lines(4), size="3")),
            ("none", "expired", byok_card()),
            rx.cond(CourseState.course_id, active_course(), start_view()),
        ),
        width="52rem",
    )


def owner_page() -> rx.Component:
    """Sahip anahtarını alan ya da girişliyken çıkış sunan sade sayfa.

    Anahtar alanı kontrolsüzdür; değer yalnız gönderimde olay yüküyle sunucuya gider
    ve doğrulanırsa backend-only `_owner_key` alanında kalır.
    """
    state = CourseState
    return page_container(
        page_header("Sahip girişi", "Sitenin sahibi kendi kurslarına ve profiline buradan girer.", "Sahip",
                    "shield-check"),
        access_bar(),
        rx.match(
            state.access,
            ("", rx.card(skeleton_lines(2), size="3")),
            ("owner", rx.flex(
                link_button("Profilim", PROFILE_PATH, icon="user-round", variant="soft"),
                link_button("Yeni kurs", NEW_COURSE_PATH, icon="circle-plus"),
                spacing="3", wrap="wrap",
            )),
            rx.card(
                rx.form(
                    rx.flex(
                        rx.cond(state.access == "local", alert(
                            "Yerel sahip modu açık: kimliksiz istekler zaten sahip sayılıyor.", tone="gray", icon="info",
                            role="status",
                        )),
                        field_label("Sahip anahtarı", "owner_key"),
                        rx.input(id="owner_key", name="owner_key", type="password", auto_complete="off",
                                 max_length=512, size="3", required=True),
                        rx.cond(state.access_error, alert(state.access_error)),
                        rx.button(rx.icon("log-in", size=16), "Giriş yap", type="submit", size="3",
                                  width="fit-content"),
                        direction="column", spacing="3",
                    ),
                    on_submit=state.owner_login, reset_on_submit=True, width="100%",
                ),
                size="3",
            ),
        ),
        width="32rem",
    )
