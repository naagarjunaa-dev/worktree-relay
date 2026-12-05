use regex::Regex;
use std::sync::LazyLock;

pub const REDACTED_MARKER: &str = "[REDACTED]";
const MAX_LINE_BUFFER_BYTES: usize = 16 * 1024;
const MIN_LITERAL_SECRET_LEN: usize = 6;

static BEARER_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?i)(authorization\s*[:=]\s*(?:bearer|basic|token)\s+)[^\s"']+"#)
        .expect("valid bearer regex")
});

static ENV_ASSIGN_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"(?i)((?:[A-Z0-9_]*?(?:API_?KEY|AUTH_?TOKEN|ACCESS_?TOKEN|SECRET_?KEY|CLIENT_?SECRET|PASSWORD|PASSWD|PRIVATE_?KEY|WEBHOOK_?SECRET|VAPID_?PRIVATE_?KEY))[A-Z0-9_]*\s*=\s*)(?:"[^"]*"|'[^']*'|[^\s#;]+)"#,
    )
    .expect("valid env assignment regex")
});

static TOKEN_PATTERNS_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?:sk-(?:ant-|proj-|svcacct-)?[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})",
    )
    .expect("valid token patterns regex")
});

static PEM_BLOCK_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")
        .expect("valid PEM regex")
});

/// Real-time secret scrubber applied to stdout, stderr, and PTY streams.
#[derive(Debug, Clone)]
pub struct SecretRedactor {
    literals: Vec<String>,
}

impl SecretRedactor {
    pub fn new(secret_values: impl IntoIterator<Item = String>) -> Self {
        let mut literals: Vec<String> = secret_values
            .into_iter()
            .filter(|s| s.len() >= MIN_LITERAL_SECRET_LEN)
            .collect();
        // Replace longest secrets first so prefix overlaps do not leave tails unmasked.
        literals.sort_by_key(|a| std::cmp::Reverse(a.len()));
        literals.dedup();
        Self { literals }
    }

    pub fn scrub(&self, input: &str) -> String {
        let mut out = input.to_owned();
        for secret in &self.literals {
            if out.contains(secret.as_str()) {
                out = out.replace(secret.as_str(), REDACTED_MARKER);
            }
        }
        out = PEM_BLOCK_RE.replace_all(&out, REDACTED_MARKER).into_owned();
        out = BEARER_RE
            .replace_all(&out, format!("$1{REDACTED_MARKER}"))
            .into_owned();
        out = ENV_ASSIGN_RE
            .replace_all(&out, format!("$1{REDACTED_MARKER}"))
            .into_owned();
        out = TOKEN_PATTERNS_RE
            .replace_all(&out, REDACTED_MARKER)
            .into_owned();
        out
    }
}

/// Line-buffered streaming wrapper so secrets split across read() chunks are still redacted.
#[derive(Debug)]
pub struct StreamingRedactor {
    redactor: SecretRedactor,
    pending: String,
}

impl StreamingRedactor {
    pub fn new(redactor: SecretRedactor) -> Self {
        Self {
            redactor,
            pending: String::new(),
        }
    }

    pub fn push_chunk(&mut self, chunk: &str) -> Option<String> {
        self.pending.push_str(chunk);

        if let Some(last_nl) = self.pending.rfind('\n') {
            let ready = self.pending[..=last_nl].to_owned();
            let remainder = self.pending[last_nl + 1..].to_owned();
            self.pending = remainder;
            return Some(self.redactor.scrub(&ready));
        }

        if self.pending.len() >= MAX_LINE_BUFFER_BYTES {
            let flushed = std::mem::take(&mut self.pending);
            return Some(self.redactor.scrub(&flushed));
        }

        None
    }

    pub fn finish(&mut self) -> Option<String> {
        if self.pending.is_empty() {
            return None;
        }
        let flushed = std::mem::take(&mut self.pending);
        Some(self.redactor.scrub(&flushed))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scrubs_known_tokens_and_env_values() {
        let redactor = SecretRedactor::new(["my-super-secret-value".to_owned()]);
        let raw = concat!(
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig\n",
            "OPENAI_API_KEY=sk-proj-1234567890abcdef1234567890\n",
            "GOOGLE_KEY=AIzaSyA1234567890123456789012345\n",
            "token=my-super-secret-value\n",
        );
        let scrubbed = redactor.scrub(raw);
        assert!(!scrubbed.contains("eyJhbGci"));
        assert!(!scrubbed.contains("sk-proj-"));
        assert!(!scrubbed.contains("AIzaSyA"));
        assert!(!scrubbed.contains("my-super-secret-value"));
        assert!(scrubbed.contains("OPENAI_API_KEY=[REDACTED]"));
        assert!(scrubbed.contains("Authorization: Bearer [REDACTED]"));
    }

    #[test]
    fn streaming_redactor_handles_split_chunks() {
        let redactor = SecretRedactor::new(["supersecret123".to_owned()]);
        let mut stream = StreamingRedactor::new(redactor);
        assert_eq!(stream.push_chunk("prefix super"), None);
        assert_eq!(
            stream.push_chunk("secret123 suffix\nnext"),
            Some("prefix [REDACTED] suffix\n".to_owned())
        );
        assert_eq!(stream.finish(), Some("next".to_owned()));
    }
}
