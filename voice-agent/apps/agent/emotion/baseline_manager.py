"""Transient, identity-isolated acoustic baselines built from quality observations."""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Literal

import numpy as np

from apps.agent.emotion.acoustic_models import AcousticObservation

_SCALAR_FEATURES = (
    "rms_energy_mean",
    "rms_energy_variance",
    "speech_rms_energy_median",
    "speech_rms_energy_mad",
    "speech_rms_energy_p90",
    "pitch_mean_hz",
    "pitch_median_hz",
    "pitch_std_hz",
    "pitch_range_hz",
    "voiced_frame_ratio",
    "speaking_rate_wpm",
    "pause_count",
    "average_pause_duration_ms",
    "longest_pause_duration_ms",
    "pause_duration_p50_ms",
    "pause_duration_p90_ms",
    "spectral_centroid_hz",
    "spectral_bandwidth_hz",
    "spectral_rolloff_hz",
    "spectral_flux",
    "zero_crossing_rate",
)
_VECTOR_FEATURES = ("mfcc_mean", "mfcc_std")
_OUTLIER_FLOORS = {
    "rms_energy_mean": 0.02,
    "rms_energy_variance": 0.01,
    "speech_rms_energy_median": 0.02,
    "pitch_mean_hz": 25.0,
    "pitch_median_hz": 25.0,
    "pitch_std_hz": 15.0,
    "pitch_range_hz": 30.0,
    "speaking_rate_wpm": 35.0,
    "pause_count": 2.0,
    "average_pause_duration_ms": 200.0,
    "longest_pause_duration_ms": 300.0,
}


@dataclass(frozen=True)
class BaselineSnapshot:
    observation: AcousticObservation
    scope: Literal["session", "personalized"]
    sample_count: int


@dataclass
class _Track:
    samples: deque[AcousticObservation]
    updated_at: float


class AcousticBaselineManager:
    """Keep summary-only baselines in bounded process memory; never retain raw audio."""

    def __init__(
        self,
        *,
        min_observations: int = 3,
        window_size: int = 15,
        session_ttl_s: float = 3600.0,
        personalized_ttl_s: float = 30 * 24 * 3600.0,
        max_tracks: int = 500,
    ) -> None:
        self._min_observations = max(3, min_observations)
        self._window_size = max(self._min_observations, window_size)
        self._session_ttl_s = session_ttl_s
        self._personalized_ttl_s = personalized_ttl_s
        self._max_tracks = max_tracks
        self._sessions: OrderedDict[tuple[str, int | None, str], _Track] = OrderedDict()
        self._children: OrderedDict[tuple[str, int], _Track] = OrderedDict()

    def get_baseline(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        child_profile_id: int | None = None,
        now: float | None = None,
    ) -> BaselineSnapshot | None:
        current = time.monotonic() if now is None else now
        self._expire(current)
        child_key = self._child_key(user_id, child_profile_id)
        if child_key is not None:
            track = self._children.get(child_key)
            if track is not None and len(track.samples) >= self._min_observations:
                self._children.move_to_end(child_key)
                return BaselineSnapshot(
                    self._summarize(track.samples), "personalized", len(track.samples)
                )

        session_key = self._session_key(session_id, user_id, child_profile_id)
        track = self._sessions.get(session_key)
        if track is None or len(track.samples) < self._min_observations:
            return None
        self._sessions.move_to_end(session_key)
        return BaselineSnapshot(self._summarize(track.samples), "session", len(track.samples))

    def record(
        self,
        session_id: str,
        observation: AcousticObservation,
        *,
        user_id: str | None = None,
        child_profile_id: int | None = None,
        now: float | None = None,
    ) -> bool:
        """Add one eligible observation to session and, when identified, child tracks."""
        if (
            observation.analysis_quality != "good"
            or observation.speech_duration_ms <= 0
            or observation.rms_energy_mean is None
        ):
            return False

        current = time.monotonic() if now is None else now
        self._expire(current)
        session_key = self._session_key(session_id, user_id, child_profile_id)
        session_ok = self._append(self._sessions, session_key, observation, current)

        child_key = self._child_key(user_id, child_profile_id)
        if child_key is not None:
            self._append(self._children, child_key, observation, current)
        return session_ok

    def reset_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        child_profile_id: int | None = None,
    ) -> None:
        self._sessions.pop(self._session_key(session_id, user_id, child_profile_id), None)

    def reset_personalized(self, user_id: str, child_profile_id: int) -> None:
        self._children.pop((user_id, child_profile_id), None)

    def _append(
        self,
        tracks: OrderedDict,
        key: tuple,
        observation: AcousticObservation,
        now: float,
    ) -> bool:
        track = tracks.get(key)
        if track is None:
            track = _Track(samples=deque(maxlen=self._window_size), updated_at=now)
            tracks[key] = track
        elif len(track.samples) >= self._min_observations and self._is_outlier(
            observation, track.samples
        ):
            return False

        track.samples.append(observation)
        track.updated_at = now
        tracks.move_to_end(key)
        while len(tracks) > self._max_tracks:
            tracks.popitem(last=False)
        return True

    def _is_outlier(
        self, observation: AcousticObservation, history: deque[AcousticObservation]
    ) -> bool:
        for field_name in _SCALAR_FEATURES:
            value = getattr(observation, field_name)
            if value is None:
                continue
            values = np.asarray(
                [
                    getattr(item, field_name)
                    for item in history
                    if getattr(item, field_name) is not None
                ],
                dtype=np.float64,
            )
            if values.size < self._min_observations:
                continue
            median = float(np.median(values))
            mad = float(np.median(np.abs(values - median)))
            limit = max(4.5 * 1.4826 * mad, _OUTLIER_FLOORS.get(field_name, 0.0))
            if abs(float(value) - median) > limit:
                return True

        for field_name in _VECTOR_FEATURES:
            value = getattr(observation, field_name)
            vectors = [getattr(item, field_name) for item in history]
            vectors = [item for item in vectors if item is not None]
            if value is None or len(vectors) < self._min_observations:
                continue
            baseline = np.median(np.asarray(vectors, dtype=np.float64), axis=0)
            spread = np.median(np.abs(np.asarray(vectors, dtype=np.float64) - baseline), axis=0)
            if np.any(np.abs(np.asarray(value) - baseline) > np.maximum(4.5 * 1.4826 * spread, 2.0)):
                return True
        return False

    @staticmethod
    def _summarize(samples: deque[AcousticObservation]) -> AcousticObservation:
        values: dict[str, object] = {
            "feature_version": samples[-1].feature_version,
            "analysis_quality": "good",
            "sample_rate": samples[-1].sample_rate,
        }
        for name in _SCALAR_FEATURES:
            candidates = [getattr(item, name) for item in samples]
            candidates = [item for item in candidates if item is not None]
            if candidates:
                value = float(np.median(np.asarray(candidates, dtype=np.float64)))
                values[name] = int(round(value)) if name == "pause_count" else value
        for name in _VECTOR_FEATURES:
            candidates = [getattr(item, name) for item in samples]
            candidates = [item for item in candidates if item is not None]
            if candidates:
                values[name] = np.median(np.asarray(candidates, dtype=np.float64), axis=0).tolist()
        return AcousticObservation(**values)

    def _expire(self, now: float) -> None:
        self._expire_tracks(self._sessions, now, self._session_ttl_s)
        self._expire_tracks(self._children, now, self._personalized_ttl_s)

    @staticmethod
    def _expire_tracks(tracks: OrderedDict, now: float, ttl_s: float) -> None:
        expired = [key for key, track in tracks.items() if now - track.updated_at > ttl_s]
        for key in expired:
            tracks.pop(key, None)

    @staticmethod
    def _child_key(user_id: str | None, child_profile_id: int | None) -> tuple[str, int] | None:
        if not user_id or child_profile_id is None or child_profile_id <= 0:
            return None
        return user_id, child_profile_id

    @staticmethod
    def _session_key(
        session_id: str, user_id: str | None, child_profile_id: int | None
    ) -> tuple[str, int | None, str]:
        return user_id or "", child_profile_id, session_id
