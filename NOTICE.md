# Third-party software

ClaudeDive's own code is under the [MIT licence](LICENSE).

## In the program

The released `claudedive.exe` contains these Rust crates and the crates they depend on. The versions are
in `Cargo.lock`.

| Crate | Licence | Used for |
| --- | --- | --- |
| [anyhow](https://crates.io/crates/anyhow) | MIT OR Apache-2.0 | Error messages |
| [base64](https://crates.io/crates/base64) | MIT OR Apache-2.0 | Pictures in the tool protocol |
| [clap](https://crates.io/crates/clap) | MIT OR Apache-2.0 | Command line |
| [fast_image_resize](https://crates.io/crates/fast_image_resize) | MIT OR Apache-2.0 | Scaling screenshots |
| [jpeg-encoder](https://crates.io/crates/jpeg-encoder) | (MIT OR Apache-2.0) AND IJG | Screenshots |
| [regex](https://crates.io/crates/regex) | MIT OR Apache-2.0 | Safety rules |
| [serde](https://crates.io/crates/serde) | MIT OR Apache-2.0 | Settings and protocol |
| [serde_json](https://crates.io/crates/serde_json) | MIT OR Apache-2.0 | Settings and protocol |
| [tiny-skia](https://crates.io/crates/tiny-skia) | BSD-3-Clause | Drawing |
| [windows](https://crates.io/crates/windows) | MIT OR Apache-2.0 | Windows functions |

`cargo tree` lists all of them, `cargo metadata` their licences. The JPEG encoder is based in part on the
work of the Independent JPEG Group.

## Downloaded only by `claudedive voice install`

| | Licence | From |
| --- | --- | --- |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp) | MIT | GitHub release |
| [Whisper model `small.en`](https://huggingface.co/ggerganov/whisper.cpp), converted by the whisper.cpp project | MIT | Hugging Face |

## Not included

Claude Code is installed by you and governed by Anthropic's terms. ClaudeDive only starts it. Speech
recognition, voices and fonts are those of your Windows.

## Trademarks

Claude is a trademark of Anthropic. ChatGPT and Skydive are trademarks of OpenAI. ClaudeDive is not
affiliated with, endorsed by or sponsored by either of them. Its sign, pointer and windows are drawn
for this project.
