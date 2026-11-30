"""F05 komutlarının ortak dosya yollarını ve metin kurallarını tanımlar."""

from hashlib import sha1
from pathlib import Path
from tempfile import TemporaryDirectory

EVALS_DIR = Path("evals")


def cache_path(url: str) -> Path:
    """MCP sayfasının URL'sinden Markdown cache yolunu üretir."""
    return EVALS_DIR / "cache" / f"{sha1(url.encode()).hexdigest()}.md"


def collection_name(model: str, variant: str) -> str:
    """Üretim collection'ından ayrı F05 collection adını üretir."""
    return f"eval__{variant}__{model}"


def normalize(text: str) -> str:
    """Alıntı karşılaştırması için boşluk dizilerini tek boşluğa dönüştürür."""
    return " ".join(text.split())


def write_text(path: Path, text: str) -> None:
    """Metin dosyasını önce geçici konuma yazar, sonra hedefe taşır.

    Aynı dosya sistemindeki taşıma, okuyucuların yarım çıktı görmesini
    ve yazma hatasında önceki çıktının kaybolmasını önler.

    Args:
        path: Üst dizini hazır olan hedef dosya.
        text: UTF-8 olarak yazılacak metin.

    Raises:
        OSError: Geçici dosya yazılamaz veya hedefe taşınamazsa.
    """
    # Geçici dosyayı hedefin dosya sisteminde oluştur.
    with TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
