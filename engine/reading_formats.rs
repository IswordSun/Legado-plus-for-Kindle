// SPDX-License-Identifier: AGPL-3.0-only
//! Validate the portable dictionary before exposing an external index to the reader.
use std::fs::File;
use std::io::{self, BufReader, Read, Seek, SeekFrom};

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid KLD1")
}

pub(crate) fn check_dictionary(file: &mut File) -> io::Result<usize> {
    let size = file.metadata()?.len();
    file.rewind()?;
    let mut header = [0; 12];
    file.read_exact(&mut header)?;
    let end = u32::from_le_bytes(header[4..8].try_into().unwrap());
    let count = u32::from_le_bytes(header[8..12].try_into().unwrap());
    if &header[..4] != b"KLD1"
        || !(1..=500_000).contains(&count)
        || end < 12 + 3 * count
        || end > 512 * 1024 * 1024
        || size != u64::from(end) + 16 * u64::from(count)
    {
        return Err(invalid());
    }
    // Read the sorted index once, then visit the definitions in file order.
    // At most 8 MB of offsets, even for a 512 MiB dictionary on PW2.
    let mut input = BufReader::with_capacity(65536, file);
    input.seek(SeekFrom::Start(end.into()))?;
    let mut entries = Vec::new();
    entries
        .try_reserve_exact(count as usize)
        .map_err(|_| invalid())?;
    let mut previous = None;
    for _ in 0..count {
        let mut row = [0; 16];
        input.read_exact(&mut row)?;
        let hash = u64::from_le_bytes(row[..8].try_into().unwrap());
        let offset = u32::from_le_bytes(row[8..12].try_into().unwrap());
        let len = u32::from_le_bytes(row[12..].try_into().unwrap());
        if !(3..=3881).contains(&len)
            || offset < 12
            || offset >= end
            || len > end - offset
            || previous.is_some_and(|p| p >= (hash, offset, len))
        {
            return Err(invalid());
        }
        previous = Some((hash, offset, len));
        entries.push((offset, len, hash));
    }
    entries.sort_unstable_by_key(|r| r.0);
    input.seek(SeekFrom::Start(12))?;
    let mut cursor = 12;
    let mut buffer = [0; 3881];
    for (offset, len, hash) in entries {
        if cursor != offset {
            return Err(invalid());
        }
        let bytes = &mut buffer[..len as usize];
        input.read_exact(bytes)?;
        let (key, text) = std::str::from_utf8(bytes)
            .ok()
            .and_then(|s| s.split_once('\t'))
            .ok_or_else(invalid)?;
        let actual = key.bytes().fold(14695981039346656037u64, |h, byte| {
            (h ^ u64::from(byte)).wrapping_mul(1099511628211)
        });
        if key.is_empty()
            || key.len() > 80
            || key.chars().any(char::is_control)
            || text.is_empty()
            || text.len() > 3800
            || text.contains('\0')
            || actual != hash
        {
            return Err(invalid());
        }
        cursor += len;
    }
    if cursor != end {
        return Err(invalid());
    }
    Ok(count as usize)
}
