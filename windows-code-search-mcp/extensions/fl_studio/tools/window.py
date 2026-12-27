"""FL-scoped computer-use tools for UI-only operations such as loading samples."""
import json
from fastmcp.tools.tool import ToolResult
from mcp.types import ImageContent, TextContent
from ..media.window import FLWindow, windows
from ..media.files import AUDIO_EXT, existing


def register_window_tools(tools,bridge):
    window=FLWindow()

    @tools.tool()
    def fl_get_windows(auto_start: bool = True) -> dict:
        """List visible FL windows including minimized ones. Use auto_start=false to inspect a blocked startup."""
        return windows()

    @tools.tool(live=False)
    def fl_get_window_capture(hwnd: int, max_width: int = 1600, max_height: int = 1200) -> ToolResult:
        """Capture a target FL window; return image and one-use capture_id. Covered-window capture may fail on some plugins."""
        meta,image=window.capture(hwnd,max_width,max_height)
        return ToolResult(content=[TextContent(type="text",text=json.dumps(meta)),
                                   ImageContent(type="image",data=image,mimeType="image/png")],
                          structured_content=meta)

    @tools.tool(live=False)
    def fl_focus_window(hwnd: int) -> dict:
        """Explicitly bring a specific FL window to the foreground (may interrupt the user)."""
        return window.activate(hwnd)

    @tools.tool(live=False)
    def fl_ui_pointer(capture_id: str, action: str, x: int, y: int, end_x: int | None = None, end_y: int | None = None) -> dict:
        """Click/double_click/right_click/drag in the pixels of the latest FL capture. Only foreground input.
        Use the plugin picker, sample browser and playlist with visible coordinates. Recapture after every action.
        """
        return window.pointer(capture_id,action,x,y,end_x,end_y)

    @tools.tool(live=False)
    def fl_ui_key(capture_id: str, shortcut: str) -> dict:
        """Send a shortcut to the captured foreground FL window; inspect changes afterwards."""
        return window.keys(capture_id,shortcut)

    @tools.tool(live=False)
    def fl_ui_text(capture_id: str, text: str) -> dict:
        """Type printable Unicode into the captured foreground FL window. Use only a verified input field."""
        return window.text(capture_id,text)

    @tools.tool(live=False)
    def fl_ui_file_path(capture_id: str, path: str) -> dict:
        """Type an existing music file path into an already focused FL open-file field; confirm separately.
        Supports audio samples, MIDI, saved FL presets and projects. Does not overwrite or silently import.
        """
        target=existing(path,AUDIO_EXT|{".mid",".midi",".fst",".fxp",".flp"})
        return window.text(capture_id,str(target))

    @tools.tool(live=False)
    def fl_place_pattern_clip(capture_id: str, pattern: int, x: int, y: int) -> dict:
        """Place the already-selected pattern at a verified visible Playlist grid location.
        Select a pattern, choose Draw mode and appropriate snap, capture Playlist, then supply pixel coordinates.
        Requires Playlist focus and the specified current pattern. Recapture and verify placement.
        """
        def before():
            state=bridge.send_command("project.inspect")
            if not state["playlist_focused"] or state["pattern"]!=pattern:
                raise ValueError("Playlist must be focused with the requested pattern selected")
        return window.pointer(capture_id,"click",x,y,before=before)
