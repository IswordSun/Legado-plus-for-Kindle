// One shelf row can point to several independent online book bindings. Keep the
// choice out of library_v1: older clients rewrite that snapshot on every edit.
use super::*;
use super::super::title_key;

pub(super) const DOMAIN: &str = "shelf_editions_v1";
const MAX_REVISION: u64 = (1 << 53) - 1;
const MAX_MEMBERS: usize = 256;

#[derive(Clone, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub(super) struct Family {
    revision: u64,
    selected: String,
    members: Vec<String>,
}
pub(super) type Families = BTreeMap<String, Family>;

// Use the shelf ID as the filename prefix for *all* editions, including
// inactive ones. They must still exchange notes and unsent reading positions.
pub(crate) fn all_bindings(shelf: Vec<ShelfBook>) -> impl Iterator<Item = ShelfBook> {
    shelf.into_iter().flat_map(|mut book| {
        let old = std::mem::take(&mut book.previous_bindings);
        let template = (!old.is_empty()).then(|| book.clone());
        std::iter::once(book).chain(old.into_iter().map(move |binding| {
            ShelfBook { binding, ..template.as_ref().unwrap().clone() }
        }))
    })
}

fn family(book: &ShelfBook) -> Result<Family> {
    let active = book.binding.id()?;
    let (revision, selected) = book.edition_choice.clone()
        .unwrap_or_else(|| (u64::from(!book.previous_bindings.is_empty()), active.clone()));
    // A hidden root or explicit choice can be absent from the *visible*
    // bindings. Retain both identities without making them visible again.
    let mut members = book.previous_bindings.iter().map(BookBinding::id)
        .collect::<std::result::Result<Vec<_>, _>>()?;
    members.extend([book.id.clone(), active, selected.clone()]);
    members.sort();
    members.dedup();
    Ok(Family { revision, selected, members })
}

pub(crate) fn choose_edition(book: &mut ShelfBook, target: &BookBinding) -> Result<()> {
    let row = family(book)?;
    let id = target.id()?;
    if row.revision >= MAX_REVISION ||
        (row.members.len() >= MAX_MEMBERS && !row.members.contains(&id)) {
        return Err("edition limit reached".into());
    }
    book.edition_choice = Some((row.revision + 1, id));
    Ok(())
}

pub(super) fn snapshot(shelf: &[ShelfBook]) -> Result<Families> {
    let mut rows = Families::new();
    for book in shelf.iter().filter(|b| !b.previous_bindings.is_empty() || b.edition_choice.is_some()) {
        let row = family(book)?;
        if row.members.len() >= 2 { rows.insert(book.id.clone(), row); }
    }
    Ok(rows)
}

fn validate(rows: &Families, library: &Collection) -> Result<()> {
    let mut seen = BTreeSet::new();
    for (root, row) in rows {
        if !(1..=MAX_REVISION).contains(&row.revision) || !(2..=MAX_MEMBERS).contains(&row.members.len())
            || !row.members.is_sorted() || !row.members.contains(root) || !row.members.contains(&row.selected) {
            return Err("invalid edition choice".into());
        }
        let original = library.books.get(root).ok_or("missing edition root")?;
        let name = title_key(&original.name);
        let author = title_key(&original.author);
        for id in &row.members {
            let b = library.books.get(id).ok_or("missing edition member")?;
            if name.is_empty() || !seen.insert(id) || b.binding.source == local_books::SOURCE
                || title_key(&b.name) != name || title_key(&b.author) != author {
                return Err("inconsistent edition group".into());
            }
        }
    }
    Ok(())
}

// An independently created family can use a different shelf identity. Neither
// side may silently re-key positions or folders belonging to the other root.
fn conflicts(rows: &Families, local: &Families) -> BTreeSet<String> {
    let owners: BTreeMap<_, _> = rows.iter()
        .flat_map(|(root, row)| row.members.iter().map(move |id| (id, root))).collect();
    let mut blocked = BTreeSet::new();
    for (root, row) in local {
        for id in &row.members {
            if let Some(&owner) = owners.get(id) {
                if owner != root {
                    blocked.insert(root.clone());
                    blocked.insert(owner.clone());
                }
            }
        }
    }
    blocked
}

fn merge(rows: &mut Families, local: &Families, blocked: &BTreeSet<String>) -> bool {
    let mut changed = false;
    for (root, edit) in local {
        if blocked.contains(root) { continue; }
        let Some(row) = rows.get_mut(root) else {
            rows.insert(root.clone(), edit.clone());
            changed = true;
            continue;
        };
        if (edit.revision, &edit.selected) > (row.revision, &row.selected) {
            row.selected.clone_from(&edit.selected);
            row.revision = edit.revision;
            changed = true;
        }
        let n = row.members.len();
        row.members.extend(edit.members.iter().cloned());
        row.members.sort();
        row.members.dedup();
        changed |= n != row.members.len();
    }
    changed
}

pub(super) async fn exchange(dav: &WebDavClient, local: &Families, library: &Collection) -> Result<(Families, bool)> {
    if library.books.values().filter(|b| b.binding.source != local_books::SOURCE).take(2).count() < 2 {
        return Ok((Families::new(), false));
    }
    timeout(Duration::from_secs(10), async {
        for _ in 0..4 {
            let (mut rows, tag) = match dav.get_versioned_domain(DOMAIN, MAX_RESPONSE).await
                .map_err(|e| dav_error(e, "WebDAV edition read failed"))? {
                Some((value, validator)) => (serde_json::from_value(value)?, Some(validator)),
                None => (Families::new(), None),
            };
            validate(&rows, library)?;
            let blocked = conflicts(&rows, local);
            if merge(&mut rows, local, &blocked) {
                validate(&rows, library)?;
                let bytes = serde_json::to_vec(&rows)?;
                if bytes.len() > MAX_RESPONSE { return Err("WebDAV edition list exceeds size limit".into()); }
                if !dav.put_versioned_domain(DOMAIN, bytes, tag.as_ref()).await
                    .map_err(|e| dav_error(e, "WebDAV edition write failed"))? {
                    continue;
                }
            }
            rows.retain(|root, _| !blocked.contains(root));
            return Ok((rows, !blocked.is_empty()));
        }
        Err("WebDAV edition list changed repeatedly".into())
    }).await?
}

// A switch performed while a request was in flight is newer than its response.
// Persist a higher revision for the next pass without touching the open book.
pub(super) fn rebase(shelf: &mut [ShelfBook], initial: &Families, rows: &Families) -> Result<bool> {
    let mut changed = false;
    for book in shelf {
        let Some((revision, selected)) = &mut book.edition_choice else { continue; };
        let Some(peer) = rows.get(&book.id) else { continue; };
        if initial.get(&book.id).is_some_and(|old| old.revision == *revision && old.selected == *selected)
            || *revision > peer.revision || *selected == peer.selected {
            continue;
        }
        if peer.revision >= MAX_REVISION { return Err("edition revision exhausted".into()); }
        *revision = peer.revision + 1;
        changed = true;
    }
    Ok(changed)
}

// A client predating this protocol may have materialized B as B.json.
// Copy, never blindly overwrite, before committing a transition to A.B.json.
// Leave B.json intact so interruption before the shelf rename is harmless.
fn migrate(progress: &Path, root: &str, old: &str) -> Result<()> {
    let from = bookmark_path(progress, old, old)?;
    let to = bookmark_path(progress, root, old)?;
    for extension in ["json", "json.annotations.json", "json.resume"] {
        let Some(data) = load_bytes(&from.with_extension(extension), MAX_RESPONSE)? else { continue; };
        let dest = to.with_extension(extension);
        match load_bytes(&dest, MAX_RESPONSE)? {
            Some(existing) if existing != data => return Err("both editions have local history".into()),
            Some(_) => {}
            None => save_bytes(&dest, &data)?,
        }
    }
    Ok(())
}

pub(super) fn project(
    shelf: &mut Vec<ShelfBook>, progress: &Path, library: &Collection, rows: &Families,
    membership: &sync_edits::Membership, archive: &[ShelfBook],
) -> Result<bool> {
    let mut changed = false;
    for (root, row) in rows {
        let visible = |id: &String| !membership.removed(id);
        let Some(active) = (if visible(&row.selected) { Some(&row.selected) }
            else { row.members.iter().find(|id| visible(id)) }) else { continue; };
        let belongs = |book: &ShelfBook| row.members.binary_search(&book.id).is_ok();
        // Don't revive a prior device-only removal just because a peer linked
        // an edition. Ordinary membership processing handles explicit restores.
        if archive.iter().any(|b| belongs(b) && visible(&b.id) && !membership.restored(&b.id)
            && !shelf.iter().any(|live| live.id == b.id)) { continue; }
        let mut existing = shelf.iter().filter(|b| belongs(b));
        let first = existing.next();
        let record = &library.books[active];
        // library_v1 identifies a binding by source + book URL. A locally
        // refreshed catalogue URL may be newer than the one stored there.
        let mut bindings = BTreeMap::new();
        for book in shelf.iter().filter(|b| belongs(b)) {
            for b in std::iter::once(&book.binding).chain(&book.previous_bindings) {
                bindings.insert(b.id()?, b);
            }
        }
        let binding = |id: &String| bindings.get(id).copied().unwrap_or(&library.books[id].binding).clone();
        let mut next = shelf.iter().find(|b| &b.id == root).or(first).cloned().unwrap_or_else(|| ShelfBook {
            id: root.clone(), binding: record.binding.clone(), name: record.name.clone(), author: record.author.clone(),
            previous_bindings: Vec::new(), edition_choice: None, last_opened: 0, cover_file: None,
            skip_shelf_refresh: false, cloud_only: false,
        });
        next.id.clone_from(root);
        next.binding = binding(active);
        next.edition_choice = Some((row.revision, row.selected.clone()));
        next.previous_bindings = row.members.iter().filter(|id| *id != active && visible(id))
            .map(binding).collect();
        if first == Some(&next) && existing.next().is_none() { continue; }
        for b in shelf.iter().filter(|b| belongs(b)) {
            next.last_opened = next.last_opened.max(b.last_opened);
            if &b.id != root { migrate(progress, root, &b.id)?; }
        }
        if first.is_some() {
            let index = shelf.iter().position(|b| &b.id == root)
                .or_else(|| shelf.iter().position(belongs)).unwrap();
            shelf[index] = next;
            shelf.retain(|b| !belongs(b) || &b.id == root);
        } else {
            shelf.push(next);
        }
        changed = true;
    }
    Ok(changed)
}
