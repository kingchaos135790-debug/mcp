# FL Studio on Windows

The `fl_studio` [toolset](../../README.md#toolsets) contains 89 `fl_*` tools. Browse them with `get_toolset` and `{"toolset":"fl_studio"}`. The gateway routes them with the usual optional `device_id`. Discovery works with FL Studio closed.

## Saved Playlist alignment

These four tools read an absolute local `.flp` path without starting FL Studio. Save first.
Supported files are FL 26.2 projects with 88-byte clip records up to 256 MiB.
Ticks start at zero, clip ends are exclusive, arrangements start at zero and tracks start at one.

1. Use `fl_get_time_markers` for the section tick and PPQ (ticks per quarter note).
2. Use `fl_get_playlist_clips` with `query` or `track` to find clip IDs and edges.
   Read IDs again after a save. Check that both reads have the same `sha256`.
3. Call `fl_validate_alignment` with `clip_id` and a unique `marker` or `expected_tick`.
   Add `previous_clip_id` and `next_clip_id` for exact joins across lanes, `grid_ticks`
   for both edges, `require_first_note` for a MIDI onset and `silent_track` for an old layer.
   A positive start delta means late. Grid checks alone can miss a whole beat.
4. Call `fl_move_clip_to_tick` with `path`, `clip_id`, `target_tick`, `expected_start_tick`,
   `expected_sha256` and a new sibling `output_path` on a hard-link capable drive.
   It verifies the copy before publishing it. Recheck both joins on the copy before opening it.

Moves preserve trims, duration, MIDI and other layers. Overlaps on one track and concurrent
copies of the same source are flagged even when intentional. Checks cover saved positions,
excluding synth latency, muted state, audio silence and inferred MIDI loops.

For the optional local regression, set `FL_ALIGNMENT_PROJECT_DIR` to the directory containing
the three reference projects ending in ` v10.flp`, ` v11.flp` and ` v12.flp`.
Run `python -m unittest discover -s tests -p "test_fl_studio_playlist*.py"` from
`windows-code-search-mcp`. All test moves use temporary copies.

## Setup on each music PC

1. Run FL Studio once using its default user data folder. From `windows-code-search-mcp`, run `..\Windows-MCP\.venv\Scripts\python.exe extensions\fl_studio\install.py`. Back up and move any conflicting scripts first.
2. In [loopMIDI](https://www.tobias-erichsen.de/software/loopmidi.html), create one port named `FLStudioMCP`. For another dedicated port, set `FL_STUDIO_MIDI_PORT` on the node to its exact name.
3. In FL Studio, press **F10** and open **MIDI**. Select the matching input, choose **FL Studio MCP Controller** and enable it. If missing, refresh the device list or reopen FL Studio.
4. Reload the FL controller after script changes. Restart the MCP node and gateway after upgrading both, then refresh the client's tool list. Run `call_toolset_tool` with `{"toolset":"fl_studio","tool_name":"fl_connection_status"}`. A live reply confirms the link.

## On-demand startup

The first live call starts loopMIDI if its port is missing, waits for the exact port and opens FL Studio if needed. MCP waits up to 35 seconds for a controller reply and retries only read-only probes. It dismisses the Welcome wizard only in a newly launched FL instance. Other dialogs need your attention. Both apps stay open independently of the MCP node.

- Use `fl_connect` before timing-sensitive actions. Pass `auto_start=false` to `fl_connection_status` or `fl_get_windows` for diagnostics without launching either app.
- Discovery, local analysis, catalog and snapshot reads, and manual Piano roll queues never launch either app. Run command-line renders separately with FL Studio closed.
- Defaults are `E:\Software\FLStudio\FL64.exe` and `E:\Software\FLStudio\loopMIDI\loopMIDI.exe`. Override them on the node with `FL_MCP_EXECUTABLE` and `FL_MCP_LOOPMIDI_EXECUTABLE`. Set `FL_MCP_AUTO_START=0` to disable automatic launches.

## Piano roll

1. Run **ComposeWithLLM** from **Tools** in the intended Piano roll. Keep it focused. Auto-trigger uses **Ctrl+Alt+Y**, which repeats the last script. Run ComposeWithLLM again after using a different script.
2. Read `fl_get_piano_roll_state`. Follow `next_offset` using `offset` and the same `snapshot_id` until it is null. The default page holds 20 notes. Reduce `limit` if the gateway rejects a large page.
3. Pass that `snapshot_id` to clear, delete or replace. These edits require an active controller, a matching project, pattern, channel and unchanged score. With `auto_trigger=false`, apply a destructive edit manually within 60 seconds.

Inspect the score after a timeout. Check `fl_get_piano_roll_info` for queued edits and use `fl_clear_request_queue` to discard them. A failed edit stops the batch, leaving later requests pending. The scripts folder contains the latest pre-edit score in `mcp_before.json`, failure details in `mcp_failed.json`, and a separate `mcp_recovery_*.json` if rollback fails.

## Step sequencer and plugins

Read the full pattern with `fl_get_step_sequence` and `steps=null`. Supply one boolean per step to `fl_set_step_sequence`, or use `fl_set_grid_bit` to edit one step. For plugins, `slot_index=-1` selects a channel generator and nonnegative indices select mixer slots.

`fl_set_plugin_param_value` writes once and checks the result on later controller calls. If the display remains unconfirmed, use `fl_get_plugin_param_value` to check it before repeating the edit.

`fl_focus_window` waits up to 500 ms for the requested window to reach the foreground. Capture that window again before sending input.

## Music plugins and analysis

- [Surge XT](https://github.com/surge-synthesizer/surge) (GPLv3) is an independent VST3 synthesizer, not a Python dependency. Install an official release (tested: 1.4.1), scan it in FL Plugin Manager, find it with `fl_get_installed_plugins`, load it using the plugin picker, then inspect/set its parameters with the normal plugin tools. For large plugin parameter lists, read the count and use `offset` and `max_params` (up to 50 per page). Do not vendor its source or binaries into this server.
- [librosa 0.11.0](https://github.com/librosa/librosa/releases/tag/0.11.0) (ISC) runs in a separate virtual environment. Use `fl_get_audio_analysis_runtime` to check dependencies and `fl_get_audio_analysis` to analyze a local audio file. Set `FL_MCP_ANALYSIS_PYTHON` to the environment's executable (default: `E:\Software\Music\MCP analysis\venv\Scripts\python.exe`). Install the dependencies in `media/requirements.txt` with pip or uv in that environment.
- `fl_get_installed_plugins` reads FL's scan database even when FL is closed. Set `FL_MCP_PLUGIN_DATABASE` for a non-default data folder. A catalog entry does not imply a valid license.
- On this PC, Surge XT factory files are on E: under `E:\Software\Music\Surge XT\Factory Data`. Ten directory junctions preserve the original paths under `C:\ProgramData\Surge XT`. Its uninstaller and VST3 stay in the standard Windows folders. Recheck these junctions and data location after any Surge XT upgrade; the installer may recreate factory folders on C:.

## Source and tests

Adapted from [karl-andres/fl-studio-mcp](https://github.com/karl-andres/fl-studio-mcp/tree/ea97844ec5a01bfa6dbc85da75e1c36dfd35e98e) under the [MIT license](LICENSE). The extension uses WinMM, serialized calls and correlated replies. Install the included scripts together with this version. The stock upstream controller uses a different reply format.

Run `..\Windows-MCP\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_fl_studio*.py"` for offline tests.
