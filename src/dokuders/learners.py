"""Özgeçmişten çıkarılan öğrenci beyanlarının şemasını tanımlar."""

from pydantic import BaseModel, Field


class BackgroundRole(BaseModel):
    """Öğrencinin beyan ettiği bir rolü taşır."""

    title: str = Field(description="Beyan edilen rol unvanı. Kişi adı veya işveren iletişim bilgisi yazma.")
    years: float | None = Field(description="Öğrencinin beyan ettiği süre, yıl olarak. Belirtilmemişse null yaz.")


class ClaimedSkill(BaseModel):
    """Öğrencinin beyan ettiği bir beceriyi taşır."""

    name: str = Field(description="Öğrencinin beyan ettiği becerinin adı.")
    years: float | None = Field(description="Öğrencinin beyan ettiği süre, yıl olarak. Belirtilmemişse null yaz.")
    level: str | None = Field(description="Öğrencinin kendi beyan ettiği seviye. Belirtilmemişse null yaz.")


class BackgroundSummary(BaseModel):
    """Ham özgeçmişin yerine kaydedilen, doğrulanmamış öğrenci beyanlarını taşır."""

    headline: str = Field(description=(
        "Öğrencinin kendi beyanlarına dayanan kısa mesleki özet. Hiçbir alana kişi adı, "
        "e-posta, telefon, adres veya işveren iletişim bilgisi yazma."
    ))
    roles: list[BackgroundRole] = Field(description="Öğrencinin kendi beyan ettiği roller ve süreler.")
    claimed_skills: list[ClaimedSkill] = Field(description="Öğrencinin doğrulanmamış beceri, süre ve seviye beyanları.")
    tools: list[str] = Field(description="Öğrencinin kullandığını beyan ettiği araçlar.")
    languages: list[str] = Field(description="Öğrencinin bildiğini beyan ettiği diller.")
