"""Streamlit'te kurs başlatma, résumé ve görüşme adımlarını gösterir."""

import os

import httpx
import streamlit as st

API_URL = os.getenv("API_URL", "http://api:8000").rstrip("/")
LEVEL_BASIS = {
    "asked": "Görüşmede verdiğin cevap",
    "background_claim": "Özgeçmiş beyanı (doğrulanmadı)",
    "learner_model": "Öğrenci modeli",
}


def api(method: str, path: str, *, allow_degraded: bool = False, **kwargs):
    """Yerel API'yi çağırır ve HTTP hatasını arayüzde gösterir.

    Hata alan widget akışını durdurmak, yanıt gelmeden kurs kimliğinin
    veya gönderilmiş cevap durumunun değişmesini önler.

    Args:
        method: İsteğin HTTP yöntemi.
        path: API'nin göreli yolu.
        allow_degraded: Healthcheck için HTTP 503 gövdesi gösterilsin mi.
        **kwargs: HTTP istemcisine iletilen JSON, dosya veya başlıklar.

    Returns:
        API'nin çözümlenmiş JSON cevabı.
    """
    # HTTP ve bağlantı hatalarının arayüz metinlerini ayrı tut.
    try:
        response = httpx.request(method, f"{API_URL}{path}", timeout=180, **kwargs)
        if response.status_code != 503 or not allow_degraded:
            response.raise_for_status()
    except httpx.HTTPStatusError as error:
        try:
            detail = error.response.json().get("detail")
        except ValueError:
            detail = None
        st.error(detail if isinstance(detail, str) else "İstek tamamlanamadı. Alanları kontrol et.")
        st.stop()
    except httpx.RequestError:
        st.error("API'ye ulaşılamadı.")
        st.stop()
    return response.json()


def render_background(model: str) -> None:
    """PDF ya da metin gönderir ve doğrulanmamış beyanları gösterir.

    Widget değerleri özgeçmiş formunda kalır. Kurs başlatma isteği yalnız
    hedef ve kaynak taşır, kayıtlı beyanları API öğrenci modelinden okur.

    Args:
        model: Beyan çıkarımında kullanılacak model kimliği.
    """
    with st.expander("Özgeçmişini ekle (isteğe bağlı)"):
        # Dosya ya da metinden yalnız birini yapısal çıkarıma gönder.
        with st.form("background"):
            pdf = st.file_uploader("PDF (en fazla 2 MB ve 20 sayfa)", type=["pdf"], max_upload_size=2)
            text = st.text_area("Veya özgeçmişini yapıştır", max_chars=20_000)
            submitted = st.form_submit_button("Beyanları çıkar")
        if submitted:
            headers = {"X-LLM-Model": model}
            if pdf is not None and pdf.size > 2 * 1024 * 1024:
                st.error("PDF en fazla 2 MB olabilir.")
            elif pdf is not None:
                st.session_state.background_summary = api(
                    "POST", "/learner/background", headers=headers,
                    files={"file": ("background.pdf", pdf.getvalue(), "application/pdf")},
                )
            elif text.strip():
                st.session_state.background_summary = api("POST", "/learner/background", headers=headers, json={"text": text})
            else:
                st.warning("Bir PDF yükle veya özgeçmiş metnini yapıştır.")

        # Yalnız API'nin döndürdüğü yapılandırılmış beyanları göster.
        if summary := st.session_state.get("background_summary"):
            st.subheader("Beyan (doğrulanmadı)")
            st.text(summary["headline"])
            for field, name_key in (("roles", "title"), ("claimed_skills", "name")):
                for item in summary[field]:
                    details = [item[name_key]]
                    if item["years"] is not None:
                        details.append(f'{item["years"]:g} yıl')
                    if item.get("level"):
                        details.append(item["level"])
                    st.text(" · ".join(details))
            if summary["tools"]:
                st.text("Araçlar · " + ", ".join(summary["tools"]))
            if summary["languages"]:
                st.text("Diller · " + ", ".join(summary["languages"]))


def submit_answer(course_id: int, question: dict, answer: str) -> None:
    """Soru numarasıyla cevabı gönderir ve başarılı adımda sayfayı yeniler.

    Cevabı istekten önce geçici state'e koymak, sağlayıcı kesilirse aynı
    cevabın tekrar gönderilmesine izin verir.

    Args:
        course_id: Görüşmesi devam eden kurs.
        question: Öğrencinin cevap verdiği numaralı soru.
        answer: Seçenek ya da serbest metin cevabı.
    """
    # Başarılı cevapta retry kaydını bırak ve checkpoint'ten güncel adımı al.
    st.session_state.course_retry = {"answer": answer, "number": question["number"]}
    api("POST", f"/courses/{course_id}/answer", json=st.session_state.course_retry)
    st.session_state.pop("course_retry", None)
    st.rerun()


def render_question(course_id: int, question: dict) -> None:
    """Önerili seçenekleri ve serbest metin girişini tek soru kartında gösterir.

    Numarayı widget anahtarına katmak, sonraki sorunun önceki metni veya
    seçim durumunu devralmasını önler.

    Args:
        course_id: Görüşmesi devam eden kurs.
        question: Kesintinin gösterilecek soru verisi.
    """
    with st.container(border=True):
        # Soruyu, gerekçeyi ve önerilen şıkkı sırasıyla göster.
        st.caption(f'Soru {question["number"]}')
        st.subheader(question["question"])
        st.caption(question["why"])
        key = f'course-{course_id}-{question["number"]}'
        for index, option in enumerate(question["options"]):
            label = f"{option} (Önerilen)" if index == question["suggested"] else option
            if st.button(label, key=f"{key}-{index}"):
                submit_answer(course_id, question, option)

        # Serbest metni göndermeden önce boş olmadığını doğrula.
        with st.form(f"{key}-other"):
            other = st.text_input("Başka", max_chars=500)
            submitted = st.form_submit_button("Cevabı gönder")
        if submitted:
            if other.strip():
                submit_answer(course_id, question, other)
            else:
                st.warning("Cevabını yaz.")


def render_brief(brief: dict) -> None:
    """Bitirilen görüşmenin başlığını, seviyesini ve doküman kapsamını gösterir.

    Seviye dayanağı öğrencinin özgeçmiş beyanıyla görüşme cevabını ayırt
    etmesini sağlar. Kapsam maddeleri dokümanın kendisine bağlanır.

    Args:
        brief: API'den gelen doğrulanmış kurs özeti.
    """
    # Başlık ve seviyeyi belge kapsamından önce göster.
    st.header(brief["title"])
    st.text(f'Seviye · {brief["level"]} ({LEVEL_BASIS[brief["level_basis"]]})')
    if brief["scope_include"]:
        st.subheader("Kapsama alınan bölümler")
        for entry in brief["scope_include"]:
            title = f'{entry["section"]} · {entry["title"]}' if entry["section"] else entry["title"]
            st.link_button(title, entry["url"])
    if brief["not_in_docs"]:
        st.subheader("Dokümanda yok")
        for topic in brief["not_in_docs"]:
            st.text(f"• {topic}")


def render_courses() -> None:
    """Yeni kurs formunu veya sayfa yenilemesinden dönen görüşmeyi açar.

    WebSocket yeniden bağlanınca Streamlit session state boş olabilir.
    URL'deki kurs kimliği yenilemede aynı görüşmenin API'den okunmasını sağlar.
    """
    st.title("Yeni kurs")
    # Sekme yenilemesinde URL'den kurs kimliğini geri yükle.
    saved_id = st.query_params.get("course")
    course_id = st.session_state.get("course_id")
    if course_id is None and saved_id and saved_id.isascii() and saved_id.isdigit() and len(saved_id) <= 10:
        course_id = st.session_state.course_id = int(saved_id)

    if course_id is not None:
        # Önce sıfırlama seçeneğini sun ki bulunamayan kurs formu engellemesin.
        if st.button("Başka bir kurs başlat"):
            st.session_state.pop("course_id", None)
            st.session_state.pop("course_retry", None)
            st.query_params.pop("course", None)
            st.rerun()
        step = api("GET", f"/courses/{course_id}/grilling")
        if step["status"] == "question":
            pending = st.session_state.get("course_retry")
            if pending and pending["number"] == step["question"]["number"]:
                if st.button("Cevabı yeniden gönder"):
                    submit_answer(course_id, pending, pending["answer"])
            else:
                st.session_state.pop("course_retry", None)
            render_question(course_id, step["question"])
        elif step["status"] == "done":
            render_brief(step["brief"])
        elif step["status"] == "resuming":
            if step["answer"] is not None:
                st.caption("Kaydedilen cevap")
                st.text(step["answer"])
            if st.button("Görüşmeye devam et"):
                api("POST", step["resume_url"])
                st.session_state.pop("course_retry", None)
                st.rerun()
        else:
            st.error(step["message"])
            if st.button("Görüşmeyi yeniden başlat"):
                api("POST", step["restart_url"])
                st.session_state.pop("course_retry", None)
                st.rerun()
        return

    # Formu API'nin güncel kaynak ve model listeleriyle doldur.
    models = api("GET", "/llms")
    sources = {item["slug"]: item["name"] for item in api("GET", "/sources")}
    goal = st.text_area("Ne öğrenmek istiyorsun?", max_chars=2000)
    source = st.selectbox("Doküman kaynağı (isteğe bağlı)", [None, *sources], format_func=lambda value: sources.get(value, "Otomatik seç"))
    model = st.selectbox("Model", models)
    render_background(model)
    # Düğme pasif yapılmaz: metin kutusu odaktan çıkmadan değerini bildirmez, ilk tıklama boşa gider.
    if st.button("Başlat", type="primary"):
        if not goal.strip():
            st.warning("Önce ne öğrenmek istediğini yaz.")
            return
        step = api("POST", "/courses", headers={"X-LLM-Model": model}, json={"goal": goal, "source_slug": source})
        st.session_state.course_id = step["course_id"]
        st.query_params["course"] = str(step["course_id"])
        st.rerun()
