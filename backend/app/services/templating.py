"""Переменные шаблона (ТЗ 6.3).

`{{account_name}}`, `{{game_name}}`, `{{bonus}}` и любые свои — подставляются в
подпись и в надписи на видео. Неизвестная переменная превращается в пустую
строку: пустое место в подписи лучше, чем `{{bonus}}` на глазах у подписчиков.

Где происходит подстановка:

* в надписях — при монтаже (тогда известен проект и его аккаунт);
* в подписи — при планировании публикации, когда уже выбран конкретный
  аккаунт, и ещё раз перед самой отправкой: подпись можно было отредактировать
  руками и снова вписать туда переменную.
"""

import re

TIKTOK_APP_HASHTAG_LIMIT = 5


def hashtag_count(caption: str) -> int:
    return len(re.findall(r"(?<!\w)#\w+", caption))

# Имя переменной — латиница, цифры и подчёркивания; пробелы внутри скобок
# допускаем, руками их ставят часто.
VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")

# Переменные, которые система знает сама. Пользовательские хранятся в
# `videos.structure_json["variables"]`.
BUILTIN_NAMES = ("account_name", "project_name")


def render(text: str | None, variables: dict[str, str] | None) -> str:
    """Подставить значения. Неизвестное имя → пустая строка."""
    if not text:
        return ""
    values = variables or {}
    substituted = VARIABLE.sub(lambda match: str(values.get(match.group(1), "") or ""), text)
    return tidy(_drop_emptied_lines(text, substituted))


def _drop_emptied_lines(before: str, after: str) -> str:
    """Выбросить строки, опустевшие из-за подстановки.

    Строка из одной незаполненной переменной превращается в пустую и выглядит
    случайным разрывом абзаца. При этом пустые строки, которые пользователь
    поставил сам, остаются: сравниваем построчно с исходным текстом.
    """
    original = before.splitlines()
    result = after.splitlines()
    if len(original) != len(result):
        # Значение с переносом строки сдвинуло нумерацию — тогда не рискуем.
        return after
    return "\n".join(
        line for line, source in zip(result, original) if line.strip() or not source.strip()
    )


def tidy(text: str) -> str:
    """Убрать следы пустых подстановок.

    Незаполненная переменная оставляет после себя дыру: «Бонус {{bonus}}!»
    превращается в «Бонус !», а строка из одной переменной — в пустую. Читатель
    подписи видит неряшливость, поэтому подчищаем: лишние пробелы, пробел перед
    знаком препинания и лишние пустые строки.

    Правила намеренно осторожные — двойной перенос строки между текстом и
    хештегами это разделение абзацев, его трогать нельзя.
    """
    # Пробелы схлопываем только внутри строк, переносы не трогаем.
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+([,.!?;:])", r"\1", text)
    text = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[ \t]+", "", text, flags=re.MULTILINE)
    # Три и больше переносов подряд — это осиротевшая строка, а не абзац.
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def used_in(text: str | None) -> set[str]:
    """Какие переменные встречаются в тексте."""
    return set(VARIABLE.findall(text or ""))


def collect(
    structure: dict | None,
    *,
    project_name: str = "",
    account_login: str | None = None,
) -> dict[str, str]:
    """Собрать словарь подстановки для проекта.

    Пользовательские значения перебить встроенные не могут: `{{account_name}}`
    должен означать аккаунт, куда уходит публикация, а не то, что кто-то
    записал в поле с таким же именем.
    """
    variables = {str(k): str(v) for k, v in (structure or {}).get("variables", {}).items()}
    variables["project_name"] = project_name
    variables["account_name"] = account_login or ""
    return variables


def compose_caption(video, override: str | None, account,
                    *, batch_hashtags: list[str] | None = None) -> str:
    """Подпись публикации: текст, переменные и хештеги.

    Переменные подставляем здесь, а не при монтаже: только на этом шаге
    известно, в какой аккаунт уходит ролик, а `{{account_name}}` — про него.
    Подпись сохраняется уже подставленной, поэтому в списке публикаций видно
    ровно то, что уйдёт в ленту.
    """
    structure = video.structure_json or {}
    caption = override if override is not None else structure.get("caption", "")
    caption = render(
        caption,
        collect(structure, project_name=video.name, account_login=account.login),
    )
    # Keep campaign tags in their own final block even when the AI already put
    # one in the caption body. Ordinary project tags remain editable.
    required = [str(tag).strip().lstrip("#") for tag in structure.get("requiredHashtags", [])]
    required_keys = {tag.casefold() for tag in required if tag}
    for tag in required:
        if tag:
            caption = re.sub(rf"(?<!\w)#{re.escape(tag)}(?!\w)", "", caption, flags=re.IGNORECASE)
    caption = tidy(caption)
    present = {tag.casefold() for tag in re.findall(r"(?<!\w)#(\w+)", caption)}
    missing = []
    for raw in [*structure.get("hashtags", []), *(batch_hashtags or [])]:
        tag = str(raw).strip().lstrip("#")
        if tag and tag.casefold() not in present and tag.casefold() not in required_keys:
            missing.append(f"#{tag}")
            present.add(tag.casefold())
    for tag in required:
        if tag and tag.casefold() not in present:
            missing.append(f"#{tag}")
            present.add(tag.casefold())
    tags = " ".join(missing)
    return "\n\n".join(part for part in (caption, tags) if part)
