# FL Studio on Windows

The `fl_studio` [toolset](../../README.md#toolsets) contains 61 `fl_*` tools. Browse them with `get_toolset` and `{"toolset":"fl_studio"}`. The gateway routes them with the usual optional `device_id`. Discovery works with FL Studio closed.

## Setup on each music PC

1. Run FL Studio once using its default user data folder. From `windows-code-search-mcp`, run `..\Windows-MCP\.venv\Scripts\python.exe extensions\fl_studio\install.py`. Back up and move any conflicting scripts first.
2. Start [loopMIDI](https://www.tobias-erichsen.de/software/loopmidi.html), create one port named `FLStudioMCP`, and keep the app running. For another dedicated port, set `FL_STUDIO_MIDI_PORT` on the node to its exact name.
3. In FL Studio, press **F10** and open **MIDI**. Select the matching input, choose **FL Studio MCP Controller** and enable it. If missing, refresh the device list or reopen FL Studio.
4. Restart the MCP node after installing the extension and refresh the client's tool list. Run `call_toolset_tool` with `{"toolset":"fl_studio","tool_name":"fl_connection_status"}`. A live reply confirms the link.

## Piano roll

Run **ComposeWithLLM** from the target Piano roll’s **Tools** menu once per session and again after using another script. Keep that Piano roll focused. Auto-trigger uses **Ctrl+Alt+Y** to repeat the last script. With `auto_trigger=false`, apply the queue manually. `fl_get_piano_roll_state` reads the last exported snapshot.

The queue is shared by this Windows user. Verify the target pattern and pending requests before triggering. Use `fl_clear_request_queue` to discard pending edits. After a timeout, check the project before retrying.

## Source and tests

Adapted from [karl-andres/fl-studio-mcp](https://github.com/karl-andres/fl-studio-mcp/tree/ea97844ec5a01bfa6dbc85da75e1c36dfd35e98e) under the [MIT license](LICENSE). The extension uses WinMM, serialized calls and correlated replies. Install the included scripts together with this version. The stock upstream controller uses a different reply format.

Run `..\Windows-MCP\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_fl_studio*.py"` for offline tests.
