# Third-party notices

ClaudeDive's own code is released under the [MIT licence](LICENSE). It depends
on the third-party components below, which are installed from PyPI by `pip`
(or downloaded at first run, for the speech model). **None of them is
redistributed in this repository.** Each remains under its own licence.

Licences were checked from the installed package metadata
(`importlib.metadata`, `License-Expression` / `License` / classifiers) of the
versions listed. Later versions may differ; check upstream when you update.

| Component | Version checked | Licence | Used for |
| --- | --- | --- | --- |
| [PySide6](https://pypi.org/project/PySide6/) (Qt for Python, with `PySide6_Essentials`, `shiboken6` and the Qt libraries) | 6.12.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only; ClaudeDive uses it under **LGPLv3** | User interface |
| [Vosk](https://pypi.org/project/vosk/) | 0.3.45 | Apache-2.0 | Offline wake word and speech-to-text |
| `vosk-model-small-en-us-0.15` | 0.15 | Apache-2.0 | English speech model; **downloaded at first run** from the Vosk project's model server into `~/.claudedive`, not included or redistributed here |
| [sounddevice](https://pypi.org/project/sounddevice/) | 0.5.6 | MIT | Microphone input |
| [PortAudio](http://www.portaudio.com/) (bundled in the sounddevice wheel) | as bundled | MIT | Audio I/O library used by sounddevice |
| [mss](https://pypi.org/project/mss/) | 10.2.0 | MIT | Screen capture |
| [Pillow](https://pypi.org/project/pillow/) | 13.0.0 | MIT-CMU | Image scaling and JPEG encoding |
| [MCP Python SDK](https://pypi.org/project/mcp/) (`mcp`) | 2.4.0 | MIT | MCP tool server that Claude Code talks to |
| [NumPy](https://pypi.org/project/numpy/) | 2.5.5 | BSD-3-Clause (the wheel also bundles parts under 0BSD, MIT, Zlib and CC0-1.0) | Audio level and buffer handling |

Development only: [pytest](https://pypi.org/project/pytest/) 9.2.0, MIT.

The packages above pull in further dependencies of their own (for example the
MCP SDK depends on `anyio`, `httpx2`, `pydantic`, `starlette`, `uvicorn` and
others, and the Vosk wheel bundles the Kaldi-based `libvosk` library and
MinGW runtime DLLs). Those are installed by `pip` under their own licences;
see each package's metadata for details.

## Qt / PySide6 and the LGPL

ClaudeDive imports PySide6 as an unmodified, separately installed Python
package and does not ship Qt binaries. Under the LGPLv3 you may replace the
installed PySide6/Qt with your own build (for example with
`pip install` of another version). The Qt and PySide6 source code is available
from the Qt Project at <https://code.qt.io/>.

## External services and tools (not distributed)

- **Claude Code** (the `claude` CLI) is installed separately by the user and is
  governed by Anthropic's terms. ClaudeDive only starts it.
- **Windows APIs** (`user32`, `SendInput`, `SetWindowDisplayAffinity`) are part
  of the operating system.

## Trademarks and artwork

Claude is a trademark of Anthropic. Skydive and ChatGPT are trademarks of
OpenAI. ClaudeDive is not affiliated with, endorsed by or sponsored by either
company. The pointer is original artwork created for this project and is
covered by the project's MIT licence. The mascot is a fan-made pixel drawing
of the Claude Code terminal figure; that character belongs to Anthropic, is
used here only to show which product this tool drives, and is not covered by
the MIT licence.
