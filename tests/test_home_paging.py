"""Real touch gestures must settle on the visible home page, including over icons."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from moki.app import Moki
from moki.config import SCREEN_HEIGHT, HOME_APPS_PER_PAGE
from moki.handlers.touch import TouchHandler
from moki.managers.carousel import SmoothCarousel
from moki.models import AppScreen
from moki.ui.home_launcher import HomeAppEntry, app_center, visible_app_indices
from moki.ui.renderer import Renderer


def make_app(page=0, icon=None, count=HOME_APPS_PER_PAGE + 1):
    app = Moki.__new__(Moki)
    app.app_screen = AppScreen.HOME
    app.setup_menu = SimpleNamespace(is_open=False)
    app.renderer = SimpleNamespace(
        _home_apps=[HomeAppEntry(str(i), object()) for i in range(count)],
        invalidate=MagicMock(),
    )
    app.home_pager = SmoothCarousel()
    app._sync_home_pager_limits()
    app.home_pager.scroll_x = float(page)
    app.home_pager.target_index = page
    app._home_touch = TouchHandler()
    app._home_touch_active = False
    app._pressed_button = None
    app._home_icon_at_pos = MagicMock(return_value=icon)
    app._open_home_app = MagicMock()
    return app


def swipe(app, delta, *, move=True):
    start = (360, 640)
    end = (360, 640 + delta)
    with patch('moki.handlers.touch.time.time', return_value=100):
        app._handle_touch_down(start)
    if move:
        app._home_touch.on_move(end)
    with patch('moki.handlers.touch.time.time', return_value=101):
        app._handle_home_touch_up(end)
    for _ in range(90):
        app.home_pager.update(1 / 60)


@pytest.mark.parametrize('icon', [None, 'musik'])
def test_left_swipe_reaches_second_page(icon):
    app = make_app(icon=icon)
    swipe(app, -250)
    assert app.home_pager.scroll_x == 1
    app._open_home_app.assert_not_called()


def test_right_swipe_returns_to_first_page():
    app = make_app(page=1)
    swipe(app, 250)
    assert app.home_pager.scroll_x == 0


def test_long_swipe_advances_one_page_not_two():
    app = make_app(count=HOME_APPS_PER_PAGE * 3)
    swipe(app, -900)
    assert app.home_pager.scroll_x == 1


@pytest.mark.parametrize('page,delta', [(0, 250), (1, -250)])
def test_swipe_at_edge_stays_on_valid_page(page, delta):
    app = make_app(page=page)
    swipe(app, delta)
    assert app.home_pager.scroll_x == page


def test_release_position_is_used_without_motion_event():
    app = make_app()
    swipe(app, -250, move=False)
    assert app.home_pager.scroll_x == 1


def test_tap_on_anna_after_swipe_opens_app():
    app = make_app()
    swipe(app, -250)
    assert app.home_pager.scroll_x == 1
    app._home_icon_at_pos.return_value = 'anna'
    swipe(app, 0)
    app._open_home_app.assert_called_once_with('anna')


def test_small_drag_over_icon_does_not_launch_app():
    app = make_app(icon='musik')
    swipe(app, -25)
    assert app.home_pager.scroll_x == 0
    app._open_home_app.assert_not_called()


def test_rendered_icons_follow_finger_once():
    renderer = Renderer.__new__(Renderer)
    renderer.screen = MagicMock()
    renderer._home_background = None
    renderer._home_apps = [HomeAppEntry('musik', object())]
    renderer._draw_home_icon_at = MagicMock()
    renderer._draw_home_page_dots = MagicMock()
    ctx = SimpleNamespace(home_dragging=True, home_drag_offset=-200,
                          home_page_scroll=0, pressed_button=None,
                          home_page_index=0, toast_message=None)
    with patch('moki.ui.renderer.icon_hit_rect', side_effect=lambda center: center):
        renderer._draw_home_screen(ctx)
    center = renderer._draw_home_icon_at.call_args.args[1]
    x, y = app_center(0, 0)
    assert center == (x, y - 200)


def test_hit_target_matches_rendered_position_during_drag():
    app = make_app()
    app._home_touch_active = True
    app._home_touch.dragging = True
    app._home_touch.drag_offset = -10
    app._home_touch.is_swiping = False
    x, y = app_center(0, 0)
    with patch('moki.app.icon_hit_rect', side_effect=lambda center: SimpleNamespace(collidepoint=lambda pos: pos == center)):
        assert Moki._home_icon_at_pos(app, (x, y - 10)) == '0'


def test_adjacent_page_is_drawn_as_soon_as_it_enters_view():
    assert HOME_APPS_PER_PAGE in visible_app_indices(HOME_APPS_PER_PAGE + 1, 0.33)
    assert 0 in visible_app_indices(HOME_APPS_PER_PAGE + 1, 0.67)
