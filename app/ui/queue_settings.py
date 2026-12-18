"""参数编辑范围：未选择时编辑队列默认值，选中后只编辑所选文件。"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Callable, Generic, TypeVar, cast

from app.core.ai import AiSettings
from app.core.encoder import EncodeSettings
from app.core.gif import GifSettings
from app.core.image import ImageSettings
from app.ui.widgets import PropertyTabs, QueueTable, RowState

VideoSettings = EncodeSettings | AiSettings | GifSettings
S = TypeVar("S", bound=VideoSettings | ImageSettings)


class QueueEditor(Generic[S]):
    """每页签一个默认值。单独参数跟 RowState 走，重排保留，删行即丢弃。"""

    def __init__(
        self, table: QueueTable, tabs: PropertyTabs, files: list[Path],
        states: dict[Path, RowState], defaults: list[S],
        load: Callable[[S], None], refresh: Callable[[], None],
    ):
        self.table = table
        self.tabs = tabs
        self.files = files
        self.states = states
        self.defaults = defaults
        self.load = load
        self.refresh = refresh
        tabs.default_btn.clicked.connect(table.clearSelection)
        tabs.reset_btn.clicked.connect(self.reset)
        tabs.apply_btn.clicked.connect(self.apply_all)
        self.show_selection()

    def selected(self) -> list[Path]:
        return [self.files[i] for i in self.table.selected_rows() if i < len(self.files)]

    def get(self, path: Path, tab: int) -> S:
        state = self.states.get(path)
        if state and tab in state.overrides:
            return cast(S, state.overrides[tab])
        return self.defaults[tab]

    def _scope(self, paths: list[Path]) -> None:
        tab = self.tabs.currentIndex()
        custom = any(tab in self.states[p].overrides for p in paths)
        self.tabs.set_scope(len(paths), custom, bool(self.files))

    def show_selection(self) -> None:
        paths = self.selected()
        tab = self.tabs.currentIndex()
        self.load(self.get(paths[0], tab) if paths else self.defaults[tab])
        self._scope(paths)

    def edit(self, tab: int, values: S, field: str) -> list[Path]:
        paths = self.selected()
        if not paths:
            self.defaults[tab] = values
            return [p for p in self.files if tab not in self.states[p].overrides]
        # 多选时只改动用户碰过的字段，例如统一质量不能连带统一格式。
        fields = ("scale_percent", "custom_w", "custom_h") if field == "scale_percent" else (field,)
        delta = {key: getattr(values, key) for key in fields}
        for p in paths:
            self.states[p].overrides[tab] = replace(self.get(p, tab), **delta)
        self._scope(paths)
        return paths

    def reset(self) -> None:
        tab = self.tabs.currentIndex()
        for p in self.selected():
            self.states[p].overrides.pop(tab, None)
        self.show_selection()
        self.refresh()

    def apply_all(self) -> None:
        tab = self.tabs.currentIndex()
        paths = self.selected()
        if paths:
            self.defaults[tab] = self.get(paths[0], tab)
        for state in self.states.values():
            state.overrides.pop(tab, None)
        if paths:
            self.table.clearSelection()
        else:
            self.show_selection()
        self.refresh()
