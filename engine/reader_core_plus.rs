// SPDX-License-Identifier: AGPL-3.0-only
// Included by the pinned reader-core patch. Keep all URL construction, TLS,
// credentials, validator handling and 404/409 handling in the same DAV client.
impl WebDavClient {
    fn plus_url(
        &self,
        folder: &str,
        path: &[&str],
        collection: bool,
    ) -> Result<Url, ReaderCoreError> {
        if !matches!(
            folder,
            "Sync" | "Books" | "Sources" | "Covers" | "Fonts" | "Dictionaries"
        ) || path.len() > 13
            || (!collection && path.is_empty())
            || path.iter().any(|s| {
                s.is_empty()
                    || s.len() > 255
                    || matches!(*s, "." | "..")
                    || s.contains(['/', '\\'])
                    || s.chars().any(char::is_control)
            })
        {
            return Err(ReaderCoreError::Message("invalid LegadoPlus path".into()));
        }
        let (base, _) = self.android_root("")?;
        let root = append_segments(&base, &["LegadoPlus", folder], true)?;
        append_segments(&root, path, collection)
    }

    async fn plus_ensure(&self, folder: &str) -> Result<(), ReaderCoreError> {
        let (base, _) = self.android_root("")?;
        // Cache only within a worker job, never across accounts or launches.
        for url in [
            append_segments(&base, &["LegadoPlus"], true)?,
            self.plus_url(folder, &[], true)?,
        ] {
            if self
                .plus_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .contains(url.as_str())
            {
                continue;
            }
            self.ensure_collection(&url).await?;
            self.plus_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .insert(url.to_string());
        }
        Ok(())
    }

    pub async fn plus_read<T: serde::de::DeserializeOwned>(
        &self,
        folder: &str,
        name: &str,
        limit: usize,
    ) -> Result<Option<(T, reqwest::header::HeaderValue)>, ReaderCoreError> {
        self.get_versioned_json(self.plus_url(folder, &[name], false)?, limit)
            .await
    }

    pub async fn plus_write(
        &self,
        folder: &str,
        name: &str,
        body: Vec<u8>,
        expected: Option<&reqwest::header::HeaderValue>,
    ) -> Result<bool, ReaderCoreError> {
        use sha2::{Digest, Sha256};
        let url = self.plus_url(folder, &[name], false)?;
        if expected.is_some() {
            return self.put_versioned_json(url, body, expected).await;
        }
        // Initial publication (including V1 imports) never overwrites a winner.
        // Verify stored bytes before advancing the local merge checkpoint.
        self.plus_ensure(folder).await?;
        let len = body.len();
        let hash = Sha256::digest(&body);
        if !self.put_versioned_json(url.clone(), body, None).await? {
            return Ok(false);
        }
        let Some((check, _)) = self.get_versioned_bytes(url, len).await? else {
            return Err(ReaderCoreError::Message(
                "WebDAV V2 verification missing".into(),
            ));
        };
        Ok(Sha256::digest(check) == hash)
    }

    pub async fn plus_upload(
        &self,
        folder: &str,
        name: &str,
        body: reqwest::Body,
        length: u64,
    ) -> Result<bool, ReaderCoreError> {
        let url = self.plus_url(folder, &[name], false)?;
        self.plus_ensure(folder).await?;
        self.put_original(url, body, length).await
    }

    pub async fn plus_open(
        &self,
        folder: &str,
        path: &[&str],
    ) -> Result<Option<reqwest::Response>, ReaderCoreError> {
        self.open_original(self.plus_url(folder, path, false)?)
            .await
    }

    // Some providers forbid COPY between collections. The caller keeps
    // the V1 read path and never replaces an existing V2 file.
    async fn plus_copy(
        &self,
        source: Url,
        folder: &str,
        name: &str,
    ) -> Result<bool, ReaderCoreError> {
        let destination = self.plus_url(folder, &[name], false)?;
        self.plus_ensure(folder).await?;
        let copy = Method::from_bytes(b"COPY").expect("valid WebDAV method");
        let response = self
            .request(copy, source)
            .header("Destination", destination.as_str())
            .header("Overwrite", "F")
            .send()
            .await
            .map_err(reqwest::Error::without_url)?;
        match response.status().as_u16() {
            200 | 201 | 204 | 412 => Ok(true), // verify even if another device won
            400 | 403 | 404 | 405 | 409 | 501 | 502 => Ok(false),
            _ => ensure_success(response.status(), "COPY").map(|_| false),
        }
    }

    pub async fn plus_copy_asset(&self, folder: &str, name: &str) -> Result<(), ReaderCoreError> {
        self.plus_copy(self.book_file_url(name)?, folder, name)
            .await
            .map(|_| ())
    }

    pub async fn plus_copy_book(
        &self,
        directory: &str,
        old: &str,
        name: &str,
    ) -> Result<bool, ReaderCoreError> {
        let source = self.android_book_url(directory, &[old.to_owned()], false)?;
        self.plus_copy(source, "Books", name).await
    }

    pub async fn plus_books(
        &self,
        folder: &[String],
    ) -> Result<(Url, reqwest::Response), ReaderCoreError> {
        let path: Vec<_> = folder.iter().map(String::as_str).collect();
        self.list_android_collection(self.plus_url("Books", &path, true)?)
            .await
    }
}
