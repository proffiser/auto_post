"""Подписка возможна только на автора просмотренного поста и учитывается один раз."""

from loguru import logger

from app.db.models import WarmupKind
from app.services import warmup_activity


class FollowButton:
    def __init__(self, label: str = "Follow") -> None:
        self.label = label
        self.clicks = 0

    def is_visible(self, **kwargs) -> bool:
        return True

    def inner_text(self, **kwargs) -> str:
        return self.label

    def click(self, **kwargs) -> None:
        self.clicks += 1
        self.label = "Following"


class FollowPage:
    def __init__(self, button: FollowButton) -> None:
        self.button = button
        # В «Интересном» ссылка может быть /p/, а каноническая страница — /reel/.
        self.url = "https://www.instagram.com/p/EXAMPLE/"
        self.canonical = "https://www.instagram.com/author.name/reel/EXAMPLE/"

    def goto(self, url: str, **kwargs) -> None:
        self.url = url

    def eval_on_selector_all(self, selector: str, script: str) -> list[dict]:
        if selector != "article header a[href]":
            return []
        return [
            {"href": "/explore/", "text": "Explore"},
            {"href": "/myaccount/", "text": "myaccount"},
            {"href": "/author.name/", "text": "author.name"},
        ]

    def locator(self, selector: str):
        if selector == "meta[property='og:url']":
            return self
        assert selector == "main header button, main header [role='button']"
        return self

    @property
    def first(self):
        return self

    def get_attribute(self, name: str, **kwargs) -> str:
        assert name == "content"
        return self.canonical

    def all(self) -> list[FollowButton]:
        return [self.button]


class Publisher:
    def __init__(self, button: FollowButton) -> None:
        self.page = FollowPage(button)
        self.base_url = "https://www.instagram.com"
        self.account = type("Account", (), {"login": "myaccount"})()
        self.log = logger

    def _dismiss_dialogs(self) -> None:
        pass


def test_follow_is_recorded_only_after_button_changes(monkeypatch):
    button = FollowButton()
    warmup = warmup_activity.Прогрев(Publisher(button), лимит_подписок=1)
    monkeypatch.setattr(warmup, "_пауза", lambda *args: None)
    monkeypatch.setattr(warmup, "_проверить", lambda *args: None)

    author = warmup._автор_ролика()
    assert author == "https://www.instagram.com/author.name/"
    assert warmup._подписаться_на_автора(author) is True
    assert button.clicks == 1
    assert warmup.действия == [(WarmupKind.follow, author, 0.0, "confirmed")]


def test_already_followed_author_is_not_clicked(monkeypatch):
    button = FollowButton("Following")
    warmup = warmup_activity.Прогрев(Publisher(button), лимит_подписок=1)
    monkeypatch.setattr(warmup, "_пауза", lambda *args: None)
    monkeypatch.setattr(warmup, "_проверить", lambda *args: None)

    assert warmup._подписаться_на_автора("https://www.instagram.com/author.name/") is False
    assert button.clicks == 0
    assert warmup.действия == []


def test_stale_canonical_post_is_not_followed():
    publisher = Publisher(FollowButton())
    publisher.page.canonical = "https://www.instagram.com/other/reel/OLDER/"
    warmup = warmup_activity.Прогрев(publisher, лимит_подписок=1)

    assert warmup._автор_ролика() is None


def test_warmup_follows_at_most_once_per_session(monkeypatch):
    button = FollowButton()
    warmup = warmup_activity.Прогрев(
        Publisher(button), лимит_подписок=1, шанс_подписки=1.0
    )
    monkeypatch.setattr(warmup, "_пауза", lambda *args: None)
    monkeypatch.setattr(warmup, "_проверить", lambda *args: None)
    monkeypatch.setattr(warmup, "_листать", lambda *args: None)
    monkeypatch.setattr(warmup, "_ссылки_роликов", lambda *args: ["/p/EXAMPLE/", "/p/EXAMPLE/"])

    def watch(url, maximum=None):
        warmup.p.page.url = "https://www.instagram.com/p/EXAMPLE/"
        return 1.0

    monkeypatch.setattr(warmup, "_досмотреть", watch)
    summary = warmup.провести(лимит_лайков=0)

    assert summary["подписок"] == 1
    assert button.clicks == 1
    assert [kind for kind, *_ in warmup.действия] == [WarmupKind.follow]
