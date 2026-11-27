"""日限指令的本地模糊匹配与拦截记录。

OmniBot 返回“今天已经签到过了”这类提示后，插件记录用户和指令；
当天同一用户再次发送同一指令时直接在 AstrBot 侧回放提示，
不再请求 OmniBot。匹配只作用于服务端回复文本，指令本身使用
规范化后的主命令精确比较，避免把 /guess 误判成其他指令。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
MIN_PATTERN_CHARS = 4
DEFAULT_SIMILARITY = 76

DEFAULT_PATTERNS: tuple[str, ...] = (
    "您今天已经签到过了",
    "今日已签到",
    "今天最多可抽奖",
    "今日可玩次数已用完",
    "今天已经领满红包",
    "您今天发红包次数已达上限",
)

_WORD_ONLY_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")
_COMMAND_EDGE_CHARS = "，。！？、,.!?;；:：\"'“”‘’()（）[]【】<>《》"


def normalize_text(text: Any) -> str:
    """统一全半角、大小写、emoji 与标点，供模糊匹配使用。"""
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    return _WORD_ONLY_RE.sub("", value)


def split_command(text: Any) -> tuple[str, str]:
    """返回 ``(规范化主命令, 去空白参数)``，例如 ``('/bind', 'abc123')``。"""
    value = str(text or "").strip()
    if not value:
        return "", ""
    tokens = [token for token in re.split(r"\s+", value) if token]
    for index, token in enumerate(tokens):
        token = token.strip()
        if not token or token.startswith("[CQ:") or token.startswith("@"):
            continue
        token = token.strip(_COMMAND_EDGE_CHARS)
        if token:
            args = " ".join(tokens[index + 1 :])
            return token.lower(), re.sub(r"\s+", "", args)
    return "", ""


def extract_command_key(text: Any) -> str:
    """提取规范化主命令，例如 ``/sign``、``/guess``。"""
    return split_command(text)[0]


def _partial_ratio(needle: str, haystack: str) -> float:
    if not needle or not haystack:
        return 0.0
    if len(needle) > len(haystack):
        return SequenceMatcher(None, needle, haystack).ratio()
    best = 0.0
    window = len(needle)
    step = max(1, window // 4)
    for start in range(0, len(haystack) - window + 1, step):
        score = SequenceMatcher(
            None, needle, haystack[start : start + window]
        ).ratio()
        if score > best:
            best = score
            if best >= 0.995:
                break
    return best


def match_limit_pattern(
    reply_text: Any,
    patterns: list[str],
    similarity: int = DEFAULT_SIMILARITY,
) -> str | None:
    """返回命中的规则原文；没有任何规则命中时返回 None。"""
    normalized_reply = normalize_text(reply_text)
    if not normalized_reply:
        return None

    valid: list[tuple[str, str]] = []
    for pattern in patterns:
        normalized_pattern = normalize_text(pattern)
        if len(normalized_pattern) >= MIN_PATTERN_CHARS:
            valid.append((pattern, normalized_pattern))
    if not valid:
        return None

    for pattern, normalized_pattern in valid:
        if normalized_pattern in normalized_reply:
            return pattern

    threshold = max(0.0, min(float(similarity), 100.0)) / 100.0
    best_pattern = None
    best_score = 0.0
    for pattern, normalized_pattern in valid:
        score = _partial_ratio(normalized_pattern, normalized_reply)
        if score > best_score:
            best_pattern = pattern
            best_score = score
    if best_pattern is not None and best_score >= threshold:
        return best_pattern
    return None


def today_key(now: datetime | None = None) -> str:
    current = now.astimezone(SHANGHAI_TZ) if now else datetime.now(SHANGHAI_TZ)
    return current.date().isoformat()


def record_key(platform: str, user_id: str, command: str) -> str:
    return "|".join(
        (
            str(platform or "").strip().lower(),
            str(user_id or "").strip(),
            str(command or "").strip().lower(),
        )
    )


class LimitFilterStore:
    """把规则池与当日拦截记录持久化到插件数据目录。"""

    def __init__(
        self,
        path: Path,
        patterns: list[str] | tuple[str, ...] | None = None,
        similarity: int = DEFAULT_SIMILARITY,
    ) -> None:
        self.path = Path(path)
        self.default_patterns = self._clean_patterns(
            list(patterns) if patterns else list(DEFAULT_PATTERNS)
        )
        self.similarity = max(0, min(int(similarity), 100))
        self._rules: list[str] = list(self.default_patterns)
        self._records: dict[str, dict[str, Any]] = {}
        self.load()

    @staticmethod
    def _clean_patterns(patterns: list[Any]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in patterns:
            value = str(raw or "").strip()
            normalized = normalize_text(value)
            if len(normalized) < MIN_PATTERN_CHARS or normalized in seen:
                continue
            seen.add(normalized)
            cleaned.append(value)
        return cleaned

    def load(self) -> None:
        self._rules = list(self.default_patterns)
        self._records = {}
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            self._backup_corrupt_file()
            return
        if not isinstance(data, dict):
            self._backup_corrupt_file()
            return
        rules = data.get("rules")
        if isinstance(rules, list):
            cleaned = self._clean_patterns(rules)
            if cleaned:
                self._rules = cleaned
        records = data.get("records")
        if isinstance(records, dict):
            for key, raw in records.items():
                if not isinstance(raw, dict):
                    continue
                record = self._clean_record(raw)
                if record is not None:
                    self._records[str(key)] = record
        self._prune_locked(save=False)

    def _backup_corrupt_file(self) -> None:
        try:
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            self.path.replace(backup)
        except OSError:
            pass

    @staticmethod
    def _clean_record(raw: dict[str, Any]) -> dict[str, Any] | None:
        user_id = str(raw.get("user_id") or "").strip()
        command = str(raw.get("command") or "").strip().lower()
        date = str(raw.get("date") or "").strip()
        reply = str(raw.get("reply") or "")
        if not user_id or not command or not date or not reply.strip():
            return None
        return {
            "platform": str(raw.get("platform") or "").strip().lower(),
            "user_id": user_id,
            "nickname": str(raw.get("nickname") or "").strip(),
            "command": command,
            "date": date,
            "pattern": str(raw.get("pattern") or "").strip(),
            "reply": reply,
            "created_at": float(raw.get("created_at") or 0),
            "hit_count": max(1, int(raw.get("hit_count") or 1)),
        }

    @property
    def rules(self) -> list[str]:
        return list(self._rules)

    def set_rules(self, rules: list[Any]) -> list[str]:
        cleaned = self._clean_patterns(rules)
        self._rules = cleaned or list(self.default_patterns)
        self.save()
        return self.rules

    def match(self, reply_text: Any) -> str | None:
        return match_limit_pattern(reply_text, self._rules, self.similarity)

    def record_hit(
        self,
        *,
        platform: str,
        user_id: str,
        nickname: str,
        command: str,
        pattern: str,
        reply: str,
    ) -> dict[str, Any] | None:
        user_id = str(user_id or "").strip()
        command = str(command or "").strip().lower()
        if not user_id or not command:
            return None
        self._prune_locked(save=False)
        key = record_key(platform, user_id, command)
        existing = self._records.get(key)
        hit_count = 1
        created_at = datetime.now(SHANGHAI_TZ).timestamp()
        if existing is not None:
            hit_count = int(existing.get("hit_count") or 1) + 1
            created_at = float(existing.get("created_at") or created_at)
        record = {
            "platform": str(platform or "").strip().lower(),
            "user_id": user_id,
            "nickname": str(nickname or "").strip(),
            "command": command,
            "date": today_key(),
            "pattern": str(pattern or "").strip(),
            "reply": str(reply or ""),
            "created_at": created_at,
            "hit_count": hit_count,
        }
        self._records[key] = record
        self.save()
        return dict(record)

    def find_block(
        self,
        *,
        platform: str,
        user_id: str,
        command: str,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        user_id = str(user_id or "").strip()
        command = str(command or "").strip().lower()
        if not user_id or not command:
            return None
        changed = self._prune_locked(now=now)
        key = record_key(platform, user_id, command)
        record = self._records.get(key)
        if record is None:
            if changed:
                self.save()
            return None
        if record.get("date") != today_key(now):
            self._records.pop(key, None)
            self.save()
            return None
        if changed:
            self.save()
        return dict(record)

    def increment_hit(
        self,
        *,
        platform: str,
        user_id: str,
        command: str,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        user_id = str(user_id or "").strip()
        command = str(command or "").strip().lower()
        if not user_id or not command:
            return None
        changed = self._prune_locked(now=now)
        key = record_key(platform, user_id, command)
        record = self._records.get(key)
        if record is None or record.get("date") != today_key(now):
            if changed:
                self.save()
            return None
        record["hit_count"] = int(record.get("hit_count") or 0) + 1
        self.save()
        return dict(record)

    def clear_user_command(
        self,
        *,
        platform: str,
        user_id: str,
        command: str,
    ) -> bool:
        key = record_key(platform, user_id, command)
        if self._records.pop(key, None) is None:
            return False
        self.save()
        return True

    def delete(self, key: str) -> bool:
        if self._records.pop(str(key or ""), None) is None:
            return False
        self.save()
        return True

    def clear_user(self, *, user_id: str, platform: str = "") -> int:
        user_id = str(user_id or "").strip()
        if not user_id:
            return 0
        platform = str(platform or "").strip().lower()
        pruned = self._prune_locked(save=False)
        targets = [
            key
            for key, record in self._records.items()
            if str(record.get("user_id") or "").strip() == user_id
            and (
                not platform
                or str(record.get("platform") or "").strip().lower()
                == platform
            )
        ]
        for key in targets:
            self._records.pop(key, None)
        if targets or pruned:
            self.save()
        return len(targets)

    def drop_commands(self, commands: set[str] | tuple[str, ...]) -> int:
        """删除指定指令及其参数作用域的记录，用于清理已废弃的拦截规则。"""
        needles = {
            str(command or "").strip().lower()
            for command in commands
            if str(command or "").strip()
        }
        if not needles:
            return 0
        targets = []
        for key, record in self._records.items():
            command = str(record.get("command") or "").strip().lower()
            if any(
                command == needle or command.startswith(f"{needle} ")
                for needle in needles
            ):
                targets.append(key)
        for key in targets:
            self._records.pop(key, None)
        if targets:
            self.save()
        return len(targets)

    def clear(self) -> int:
        count = len(self._records)
        self._records.clear()
        self.save()
        return count

    def _prune_locked(
        self,
        save: bool = True,
        now: datetime | None = None,
    ) -> bool:
        current = today_key(now)
        expired = [
            key for key, record in self._records.items()
            if record.get("date") != current
        ]
        for key in expired:
            self._records.pop(key, None)
        if save and expired:
            self.save()
        return bool(expired)

    def to_state(self) -> dict[str, Any]:
        self._prune_locked(save=True)
        records = sorted(
            self._records.items(),
            key=lambda item: float(item[1].get("created_at") or 0),
            reverse=True,
        )
        return {
            "rules": self.rules,
            "similarity": self.similarity,
            "date": today_key(),
            "records": [
                {"key": key, **record} for key, record in records
            ],
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "rules": self._rules,
            "records": self._records,
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        descriptor, temp_path = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            dir=str(self.path.parent),
            text=True,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
        except Exception:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise
