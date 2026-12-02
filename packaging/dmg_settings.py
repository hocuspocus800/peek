# dmgbuild settings for the shared disk image (scripts/make-dmg.sh passes the paths).
# dmgbuild writes the Finder window layout itself: no Finder, no automation prompt.
# ruff: noqa: F821  (dmgbuild provides `defines`)

app = defines["app"]
howto = defines["howto"]

format = "UDZO"
filesystem = "HFS+"

files = [app, howto]
symlinks = {"Applications": "/Applications"}
icon = defines["volume_icon"]
background = defines["background"]

show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
default_view = "icon-view"
# The background is 640 x 460 points; the window frame adds the title bar (32 pt).
window_rect = ((200, 120), (640, 492))
icon_size = 112
text_size = 13
icon_locations = {
    "Peek.app": (170, 170),
    "Applications": (470, 170),
    "How to open Peek.txt": (320, 370),
}
