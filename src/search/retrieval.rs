use super::{field, validate, LexicalQuery, Ranked, Refresh, SearchIndex};
use crate::{
    embeddings::Embeddings,
    memory::{
        io,
        store::{self, Binding, Store},
    },
    Result,
};
use serde::Serialize;
use std::{
    fs,
    path::{Path, PathBuf},
};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum SearchMode {
    Lexical,
    Semantic,
    Hybrid,
}

#[derive(Clone, Debug, Serialize)]
pub struct SearchHit {
    pub id: String,
    pub source: String,
    pub revision: String,
    pub title: String,
    pub kind: String,
    pub scope: String,
    pub snippet: String,
    pub score: f64,
}

const CONTEXT_PREFERENCE_LIMIT: usize = 8;

#[derive(Debug, Serialize)]
pub struct SearchResponse {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub project: Option<String>,
    pub hits: Vec<SearchHit>,
    pub semantic_unavailable: Option<String>,
}

pub struct ScopeContext {
    pub preferences: Vec<SearchHit>,
    pub matches: Vec<SearchHit>,
    pub semantic_unavailable: Option<String>,
}

struct ScopedSearch<'a> {
    index: SearchIndex,
    root: PathBuf,
    vault: &'a Path,
    scope: &'static str,
    _lock: fs::File,
}

impl Store {
    pub fn search_compact(
        &self,
        binding: &Binding,
        query: &str,
        limit: usize,
        mode: SearchMode,
        kind: Option<&str>,
        embeddings: Option<&mut Embeddings>,
    ) -> Result<SearchResponse> {
        validate(query, limit, kind)?;
        let mut resolved = ResolvedQuery::new(query, mode, embeddings);
        let scope = ScopedSearch::open(self, binding)?;
        let ranked = scope.rank(&mut resolved, limit, kind)?;
        let hits = scope.hits(ranked.into_iter().take(limit), &resolved.lexical)?;
        Ok(SearchResponse {
            project: (!binding.shared).then(|| binding.project.clone()),
            hits,
            semantic_unavailable: resolved.semantic_unavailable,
        })
    }

    pub fn context_scope(
        &self,
        binding: &Binding,
        query: &str,
        limit: usize,
        mode: SearchMode,
        embeddings: Option<&mut Embeddings>,
    ) -> Result<ScopeContext> {
        validate(query, limit, None)?;
        let mut resolved = ResolvedQuery::new(query, mode, embeddings);
        let scope = ScopedSearch::open(self, binding)?;
        let pinned = scope
            .index
            .recent(Some("preference"), CONTEXT_PREFERENCE_LIMIT)?;
        let candidates = limit + pinned.len();
        let ranked = scope.rank(&mut resolved, candidates, None)?;
        let matches = scope.hits(
            ranked
                .into_iter()
                .take(candidates)
                .filter(|hit| !pinned.iter().any(|pref| pref.rowid == hit.rowid)),
            &resolved.lexical,
        )?;
        let preferences = scope.hits(pinned.into_iter(), &LexicalQuery::new(""))?;
        Ok(ScopeContext {
            preferences,
            matches,
            semantic_unavailable: resolved.semantic_unavailable,
        })
    }
}

struct ResolvedQuery {
    lexical: LexicalQuery,
    empty: bool,
    mode: SearchMode,
    vector: Option<Vec<f32>>,
    semantic_unavailable: Option<String>,
}

impl ResolvedQuery {
    fn new(query: &str, mode: SearchMode, embeddings: Option<&mut Embeddings>) -> Self {
        let empty = query.trim().is_empty();
        let mut semantic_unavailable = None;
        let vector = if mode == SearchMode::Lexical || empty {
            None
        } else {
            match embeddings.map(|model| model.query(query)) {
                Some(Ok(vector)) => Some(vector),
                Some(Err(error)) => {
                    semantic_unavailable = Some(error);
                    None
                }
                None => {
                    semantic_unavailable = Some("Local embedding model is unavailable".into());
                    None
                }
            }
        };
        Self {
            lexical: LexicalQuery::new(query),
            empty,
            mode,
            vector,
            semantic_unavailable,
        }
    }
}

impl<'a> ScopedSearch<'a> {
    fn open(store: &Store, binding: &'a Binding) -> Result<Self> {
        let root = store.root(binding)?;
        let vault = binding.root.parent().ok_or("Missing parent vault")?;
        let lock = io::lock(&root, vault)?;
        let mut index = SearchIndex::open(&store.state, &root, vault, false)?;
        index.refresh(store, &root, Refresh::Incremental, false)?;
        Ok(Self {
            index,
            root,
            vault,
            scope: if binding.shared { "shared" } else { "project" },
            _lock: lock,
        })
    }

    fn rank(
        &self,
        resolved: &mut ResolvedQuery,
        limit: usize,
        kind: Option<&str>,
    ) -> Result<Vec<Ranked>> {
        if resolved.mode != SearchMode::Semantic && resolved.empty && kind.is_some() {
            return self.index.recent(kind, limit);
        }
        let ranked = self.index.rank_rows(
            &resolved.lexical,
            resolved.mode,
            resolved.vector.as_deref(),
            limit,
            kind,
        )?;
        if resolved.vector.is_some() {
            let pending = self.index.pending_count(kind)?;
            if pending > 0 {
                resolved.semantic_unavailable = Some(format!(
                    "Semantic index is incomplete ({pending} pending in scope). Run fmem index --semantic"
                ));
            }
        }
        Ok(ranked)
    }

    fn hits(
        &self,
        ranked: impl Iterator<Item = Ranked>,
        query: &LexicalQuery,
    ) -> Result<Vec<SearchHit>> {
        ranked
            .map(|hit| {
                let (revision, record) = self.index.document(hit.rowid)?;
                let id = record["id"].as_str().ok_or("Missing indexed record ID")?;
                let source = store::record(&self.root, id)?;
                let source = source.strip_prefix(self.vault).map_err(io::err)?;
                let source = source
                    .iter()
                    .map(|part| part.to_string_lossy())
                    .collect::<Vec<_>>()
                    .join("/");
                Ok(SearchHit {
                    id: id.into(),
                    source,
                    revision,
                    title: field(&record, "title")?.into(),
                    kind: field(&record, "kind")?.into(),
                    scope: self.scope.into(),
                    snippet: query.snippet(field(&record, "body")?),
                    score: hit.score,
                })
            })
            .collect()
    }
}
