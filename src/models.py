"""Pydantic data models for driving exam content, manifests, and diffs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MediaKind = Literal["image", "video"]
MediaAvailability = Literal["local", "remote_only", "missing"]


class MediaItem(BaseModel):
    """Represents an image or video asset associated with a question or answer."""

    model_config = ConfigDict(extra="forbid")

    kind: MediaKind
    sourceUrl: str
    sourceHash: str | None = None
    mimeType: str | None = None
    sizeBytes: int | None = None
    localPath: str | None = None
    sha256: str | None = None
    r2Key: str | None = None
    isFullScreen: bool = False
    availability: MediaAvailability
    redistributionConfirmed: bool = False


class AnswerOption(BaseModel):
    """Single answer option for a multiple-choice exam question."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., pattern=r"^[A-Z]$")
    sourceAnswerId: int
    text: str
    media: MediaItem | None = None


class Question(BaseModel):
    """Normalized official driving theory exam question."""

    model_config = ConfigDict(extra="forbid")

    id: str
    sourceId: str
    sourceNumericId: int
    country: str = Field(..., min_length=2, max_length=2)
    language: str = Field(..., min_length=2, max_length=5)
    licenseCategories: list[str]
    categoryId: str
    officialCategoryId: str
    basketScopeId: int
    text: str
    explanationNote: str | None = None
    answers: list[AnswerOption]
    correctAnswerId: str
    correctSourceAnswerId: int
    points: int = Field(..., ge=1, le=10)
    media: list[MediaItem] = Field(default_factory=list)
    isUsableForTesting: bool
    unusableReason: str | None = None
    sourceUpdatedAt: str | None = None
    validFrom: str | None = None
    validTo: str | None = None
    sourceUrl: str
    contentHash: str


class Category(BaseModel):
    """Official thematic category metadata."""

    model_config = ConfigDict(extra="forbid")

    id: str
    officialId: str
    basketScopeId: int
    dlAreaIds: list[int]
    name: str
    shortName: str
    pointsPerQuestion: int = Field(..., ge=1)
    examQuestionCountB: int = Field(..., ge=0)
    questionCount: int = Field(..., ge=0)
    questionCountB: int = Field(..., ge=0)


class ExamCategoryDistribution(BaseModel):
    """Per-category allocation in an official exam."""

    model_config = ConfigDict(extra="forbid")

    categoryId: str
    officialCategoryId: str
    basketScopeId: int
    name: str
    questionCount: int = Field(..., ge=1)
    pointsPerQuestion: int = Field(..., ge=1)
    maxPoints: int = Field(..., ge=1)


class ExamConfig(BaseModel):
    """Official exam configuration for a driving license category."""

    model_config = ConfigDict(extra="forbid")

    schemaVersion: int = 1
    country: str
    licenseCategory: str
    questionCount: int = Field(..., ge=1)
    maxPoints: int = Field(..., ge=1)
    passingPoints: int = Field(..., ge=1)
    durationMinutes: int = Field(..., ge=1)
    scoringRules: dict[str, str | int]
    categoryDistribution: list[ExamCategoryDistribution]
    sourceUrl: str
    verifiedAt: str


class FileChecksum(BaseModel):
    """Path and SHA-256 checksum for a published content artifact."""

    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str | None = None
    sizeBytes: int | None = None


class CountryManifest(BaseModel):
    """Per-country manifest tracking content version, integrity, and counts."""

    model_config = ConfigDict(extra="forbid")

    schemaVersion: int = 1
    country: str
    language: str
    contentVersion: int = Field(..., ge=0)
    sourceVersion: str | None = None
    sourceBulletinDate: str | None = None
    sourcePdfUrl: str | None = None
    updatedAt: str | None = None
    questionCount: int = Field(..., ge=0)
    questionCountCategoryB: int = Field(..., ge=0)
    usableQuestionCount: int = Field(..., ge=0)
    categoryCount: int = Field(..., ge=0)
    missingMediaCount: int = Field(..., ge=0)
    remoteOnlyMediaCount: int = Field(..., ge=0)
    redistributionConfirmed: bool = False
    rightsNotice: str
    files: dict[str, FileChecksum]


class GlobalCountryEntry(BaseModel):
    """Country summary inside the global manifest."""

    model_config = ConfigDict(extra="forbid")

    country: str
    name: str
    language: str
    manifestPath: str
    contentVersion: int = Field(..., ge=0)
    questionCount: int = Field(..., ge=0)
    updatedAt: str | None = None


class GlobalManifest(BaseModel):
    """Root manifest listing all supported countries."""

    model_config = ConfigDict(extra="forbid")

    schemaVersion: int = 1
    updatedAt: str | None = None
    countries: list[GlobalCountryEntry]


class ContentDiff(BaseModel):
    """Comparison summary between previous and candidate question datasets."""

    model_config = ConfigDict(extra="forbid")

    addedIds: list[str] = Field(default_factory=list)
    modifiedIds: list[str] = Field(default_factory=list)
    removedIds: list[str] = Field(default_factory=list)
    unchangedCount: int = 0
    categoriesChanged: bool = False
    examConfigChanged: bool = False

    @property
    def has_changes(self) -> bool:
        return bool(
            self.addedIds
            or self.modifiedIds
            or self.removedIds
            or self.categoriesChanged
            or self.examConfigChanged
        )
