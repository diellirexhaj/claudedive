//! A small MCP server: JSON-RPC 2.0, one message per line, over any stream.
//!
//! Only what a tool server needs: initialize, ping, tools/list, tools/call.
//! Requests are handled one after the other, because there is one mouse.

use serde_json::{Value, json};

pub const NAME: &str = "claudedive";
const LATEST_PROTOCOL: &str = "2025-11-25";
const SUPPORTED: [&str; 4] = ["2024-11-05", "2025-03-26", "2025-06-18", LATEST_PROTOCOL];

pub enum Content {
    Text(String),
    Jpeg(Vec<u8>),
}

pub struct Reply {
    pub content: Vec<Content>,
    pub is_error: bool,
}

impl Reply {
    pub fn text(text: impl Into<String>) -> Self {
        Reply { content: vec![Content::Text(text.into())], is_error: false }
    }

    pub fn error(text: impl Into<String>) -> Self {
        Reply { content: vec![Content::Text(text.into())], is_error: true }
    }
}

pub trait Handler {
    fn tools(&self) -> Value;
    fn instructions(&self) -> &str;
    fn call(&mut self, name: &str, arguments: &Value) -> Option<Reply>;
}

fn reply_json(reply: Reply) -> Value {
    use base64::Engine as _;
    let content: Vec<Value> = reply
        .content
        .into_iter()
        .map(|part| match part {
            Content::Text(text) => json!({"type": "text", "text": text}),
            Content::Jpeg(bytes) => json!({
                "type": "image",
                "mimeType": "image/jpeg",
                "data": base64::engine::general_purpose::STANDARD.encode(bytes),
            }),
        })
        .collect();
    json!({"content": content, "isError": reply.is_error})
}

fn error(id: Value, code: i64, message: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
}

/// The response to one line, or `None` when it needs none.
pub fn handle(line: &str, handler: &mut dyn Handler) -> Option<Value> {
    let Ok(message) = serde_json::from_str::<Value>(line) else {
        return Some(error(Value::Null, -32700, "Parse error"));
    };
    let method = message.get("method").and_then(Value::as_str);
    // No id: a notification. No method: a response to something we never asked.
    let (Some(id), Some(method)) = (message.get("id").cloned(), method) else {
        return None;
    };
    let empty = json!({});
    let params = message.get("params").unwrap_or(&empty);
    let result = match method {
        "initialize" => {
            let asked = params.get("protocolVersion").and_then(Value::as_str).unwrap_or(LATEST_PROTOCOL);
            let version = if SUPPORTED.contains(&asked) { asked } else { LATEST_PROTOCOL };
            json!({
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": NAME, "version": env!("CARGO_PKG_VERSION")},
                "instructions": handler.instructions(),
            })
        }
        "ping" => json!({}),
        "tools/list" => json!({"tools": handler.tools()}),
        "tools/call" => {
            let name = params.get("name").and_then(Value::as_str).unwrap_or("");
            match handler.call(name, params.get("arguments").unwrap_or(&empty)) {
                Some(reply) => reply_json(reply),
                None => return Some(error(id, -32602, &format!("Unknown tool: {name}"))),
            }
        }
        _ => return Some(error(id, -32601, "Method not found")),
    };
    Some(json!({"jsonrpc": "2.0", "id": id, "result": result}))
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Fake;

    impl Handler for Fake {
        fn tools(&self) -> Value {
            json!([{"name": "echo"}])
        }
        fn instructions(&self) -> &str {
            "hi"
        }
        fn call(&mut self, name: &str, arguments: &Value) -> Option<Reply> {
            match name {
                "echo" => Some(Reply::text(arguments["text"].as_str().unwrap_or("?"))),
                "shot" => Some(Reply { content: vec![Content::Jpeg(vec![255, 216])], is_error: false }),
                _ => None,
            }
        }
    }

    fn ask(line: &str) -> Value {
        handle(line, &mut Fake).unwrap()
    }

    #[test]
    fn initialize_agrees_on_a_known_version() {
        let r = ask(
            r#"{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}"#,
        );
        assert_eq!(r["result"]["protocolVersion"], "2025-06-18");
        let r = ask(
            r#"{"jsonrpc":"2.0","id":"a","method":"initialize","params":{"protocolVersion":"1999-01-01"}}"#,
        );
        assert_eq!(r["result"]["protocolVersion"], LATEST_PROTOCOL);
        assert_eq!(r["id"], "a");
    }

    #[test]
    fn notifications_and_stray_responses_get_no_answer() {
        assert!(handle(r#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#, &mut Fake).is_none());
        assert!(handle(r#"{"jsonrpc":"2.0","id":4,"result":{}}"#, &mut Fake).is_none());
    }

    #[test]
    fn calls_and_errors() {
        let r = ask(
            r#"{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"echo","arguments":{"text":"ë"}}}"#,
        );
        assert_eq!(r["result"]["content"][0]["text"], "ë");
        let r = ask(r#"{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"shot"}}"#);
        assert_eq!(r["result"]["content"][0]["data"], "/9g=");
        assert_eq!(
            ask(r#"{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{}}"#)["error"]["code"],
            -32602
        );
        assert_eq!(ask(r#"{"jsonrpc":"2.0","id":2,"method":"nope"}"#)["error"]["code"], -32601);
        assert_eq!(ask("{nonsense")["error"]["code"], -32700);
    }
}
