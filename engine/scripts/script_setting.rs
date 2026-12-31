// SPDX-License-Identifier: AGPL-3.0-only
//! Keep the JSON shape of jsLib and loginUi across an import / DAV round trip.
//! Script execution still borrows plain text. Do not infer types from the
//! first character: an old source can intentionally use a JSON string.
use serde::{Deserialize, Deserializer, Serialize, Serializer};
use serde_json::Value;

#[derive(Clone, Debug)]
pub struct ScriptSetting {
    text: String,
    structured: bool,
}

impl From<String> for ScriptSetting {
    fn from(text: String) -> Self {
        Self {
            text,
            structured: false,
        }
    }
}

impl std::ops::Deref for ScriptSetting {
    type Target = str;

    fn deref(&self) -> &str {
        &self.text
    }
}

impl<'de> Deserialize<'de> for ScriptSetting {
    fn deserialize<D: Deserializer<'de>>(input: D) -> Result<Self, D::Error> {
        match Value::deserialize(input)? {
            Value::String(text) => Ok(text.into()),
            value @ (Value::Array(_) | Value::Object(_)) => Ok(Self {
                text: value.to_string(),
                structured: true,
            }),
            _ => Err(serde::de::Error::custom(
                "expected source script or manifest",
            )),
        }
    }
}

impl Serialize for ScriptSetting {
    fn serialize<S: Serializer>(&self, output: S) -> Result<S::Ok, S::Error> {
        if self.structured {
            serde_json::from_str::<Value>(&self.text)
                .map_err(serde::ser::Error::custom)?
                .serialize(output)
        } else {
            output.serialize_str(&self.text)
        }
    }
}
