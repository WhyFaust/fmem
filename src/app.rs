use fmem::{
    embeddings::Embeddings,
    memory::{shared, Binding, Store},
    operations,
    search::{SearchHit, SearchMode},
    Result,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::path::PathBuf;

pub struct App {
    pub store: Store,
    pub binding: Binding,
    pub project_dir: PathBuf,
    pub read_only: bool,
    embeddings: Option<Embeddings>,
    model_error: Option<String>,
}

impl App {
    pub fn new(store: Store, project_dir: PathBuf, read_only: bool) -> Result<Self> {
        let binding = store
            .bound(&project_dir)?
            .ok_or("Memory is not configured for this project. Run fmem init.")?;
        Ok(Self {
            store,
            binding,
            project_dir,
            read_only,
            embeddings: None,
            model_error: None,
        })
    }

    pub fn check_binding(&self) -> Result<()> {
        let current = self
            .store
            .bound(&self.project_dir)?
            .ok_or("Memory was disabled. Restart fmem after configuring it.")?;
        if current.root != self.binding.root
            || current.project != self.binding.project
            || current.generation != self.binding.generation
            || current.mode != self.binding.mode
        {
            return Err("Memory binding changed. Restart fmem to select the new scope.".into());
        }
        Ok(())
    }

    fn load_model(&mut self, mode: SearchMode) {
        if matches!(mode, SearchMode::Lexical)
            || self.embeddings.is_some()
            || self.model_error.is_some()
        {
            return;
        }
        match Embeddings::load(&self.store.state) {
            Ok(model) => self.embeddings = Some(model),
            Err(error) => self.model_error = Some(error),
        }
    }

    fn selected(&self, scope: &str) -> Result<Binding> {
        match scope {
            "project" => Ok(self.binding.clone()),
            "shared" => shared::for_recall(&self.store, &self.binding)?
                .ok_or("Shared preferences have not been configured".into()),
            _ => Err("Scope must be project or shared".into()),
        }
    }

    pub fn search(
        &mut self,
        query: &str,
        limit: usize,
        mode: SearchMode,
        scope: &str,
        kind: Option<&str>,
    ) -> Result<Value> {
        self.check_binding()?;
        let binding = self.selected(scope)?;
        self.load_model(mode);
        let mut response = self.store.search_compact(
            &binding,
            query,
            limit,
            mode,
            kind,
            self.embeddings.as_mut(),
        )?;
        response.semantic_unavailable = self.search_warning(mode, response.semantic_unavailable);
        serde_json::to_value(response).map_err(|error| error.to_string())
    }

    fn search_warning(&self, mode: SearchMode, warning: Option<String>) -> Option<String> {
        if mode == SearchMode::Lexical {
            warning
        } else {
            self.model_error.clone().or(warning)
        }
    }

    pub fn context(
        &mut self,
        query: &str,
        limit: usize,
        mode: SearchMode,
        max_bytes: usize,
    ) -> Result<Value> {
        if !(2000..=64000).contains(&max_bytes) {
            return Err("Context max_bytes must be between 2000 and 64000".into());
        }
        self.check_binding()?;
        let shared = shared::for_recall(&self.store, &self.binding)?;
        self.load_model(mode);
        let mut result = ContextResponse::new(&self.binding.project);
        let mut preferences = Vec::new();
        let mut matches = Vec::new();
        for binding in std::iter::once(&self.binding).chain(shared.as_ref()) {
            let scope =
                self.store
                    .context_scope(binding, query, limit, mode, self.embeddings.as_mut())?;
            preferences.extend(scope.preferences);
            matches.extend(scope.matches);
            if let Some(warning) = self.search_warning(mode, scope.semantic_unavailable) {
                if !result.warnings.contains(&warning) {
                    result.warnings.push(warning);
                }
            }
        }
        matches.sort_by(|a, b| b.score.total_cmp(&a.score).then_with(|| a.id.cmp(&b.id)));
        matches.truncate(limit);
        result.fill(preferences, matches, max_bytes)?;
        serde_json::to_value(result).map_err(|error| error.to_string())
    }

    pub fn read(&self, id: &str, scope: &str, history: Option<usize>) -> Result<Value> {
        self.check_binding()?;
        let binding = self.selected(scope)?;
        let mut record = self.store.get(&binding, id)?;
        record["scope"] = json!(scope);
        if !binding.shared {
            record["project"] = json!(binding.project);
        }
        if let Some(limit) = history {
            record["history"] = self.store.history(&binding, id, limit)?;
        }
        Ok(record)
    }

    pub fn commit(&self, request: &Value) -> Result<Value> {
        self.writable()?;
        operations::commit(&self.store, &self.binding, request)
    }

    pub fn retry(&self, limit: usize) -> Result<Value> {
        self.writable()?;
        operations::retry_pending(&self.store, &self.binding, limit)
    }

    fn writable(&self) -> Result<()> {
        self.check_binding()?;
        if self.read_only {
            return Err("This fmem instance is read-only".into());
        }
        Ok(())
    }

    pub fn status(&self, operation_id: Option<&str>) -> Result<Value> {
        self.check_binding()?;
        if let Some(id) = operation_id {
            return Ok(json!({"receipt": operations::receipt(&self.store, &self.binding, id)?}));
        }
        Ok(json!({
            "version": env!("CARGO_PKG_VERSION"),
            "project": self.binding.project,
            "vault": self.binding.root.parent(),
            "state": self.store.state,
            "mode": self.binding.mode,
            "read_only": self.read_only,
            "vault_available": self.store.root(&self.binding).is_ok(),
            "model_loaded": self.embeddings.is_some(),
            "semantic_unavailable": self.model_error,
            "index": "rebuildable", "outbox": "durable"
        }))
    }

    pub fn index(&mut self, rebuild: bool, semantic: bool) -> Result<Value> {
        self.index_pass(rebuild, semantic, false)
    }

    pub fn poll_index(&mut self, semantic: bool) -> Result<Value> {
        self.index_pass(false, semantic, true)
    }

    fn index_pass(&mut self, rebuild: bool, semantic: bool, incremental: bool) -> Result<Value> {
        self.check_binding()?;
        if semantic {
            self.load_model(SearchMode::Semantic);
            if let Some(error) = &self.model_error {
                return Err(error.clone());
            }
        }
        let mut reports = Vec::new();
        for scope in ["project", "shared"] {
            if scope == "shared" && shared::for_recall(&self.store, &self.binding)?.is_none() {
                continue;
            }
            let binding = self.selected(scope)?;
            let model = if semantic {
                self.embeddings.as_mut()
            } else {
                None
            };
            let report = if incremental {
                self.store.update_index(&binding, model)?
            } else {
                self.store.index(&binding, rebuild, model)?
            };
            reports.push(json!({"scope": scope, "index": report}));
        }
        Ok(json!({"reports": reports}))
    }
}

#[derive(Serialize)]
struct ContextResponse<'a> {
    project: &'a str,
    preferences: Vec<SearchHit>,
    matches: Vec<SearchHit>,
    truncated: bool,
    warnings: Vec<String>,
    usage: &'static str,
}

impl<'a> ContextResponse<'a> {
    fn new(project: &'a str) -> Self {
        Self {
            project,
            preferences: Vec::new(),
            matches: Vec::new(),
            truncated: false,
            warnings: Vec::new(),
            usage: "Check each candidate's relevance to the task. Scores express rank, not confidence. Read complete records before applying rules; omit unrelated entries. Current user instructions take precedence.",
        }
    }

    fn fill(
        &mut self,
        preferences: Vec<SearchHit>,
        matches: Vec<SearchHit>,
        max_bytes: usize,
    ) -> Result<()> {
        let mut bytes = json_bytes(self)?;
        for (output, candidates) in [
            (&mut self.preferences, preferences),
            (&mut self.matches, matches),
        ] {
            for hit in candidates {
                let added = json_bytes(&hit)? + usize::from(!output.is_empty());
                if bytes + added <= max_bytes {
                    bytes += added;
                    output.push(hit);
                } else if !self.truncated {
                    self.truncated = true;
                    bytes -= "false".len() - "true".len();
                }
            }
        }
        Ok(())
    }
}

fn json_bytes(value: &impl Serialize) -> Result<usize> {
    serde_json::to_vec(value)
        .map(|encoded| encoded.len())
        .map_err(|error| error.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn context_budget_matches_json_size_at_item_boundaries() {
        let hit = |id: &str, score| SearchHit {
            id: id.into(),
            source: format!("Projects/учебный/Records/{id}/Заметка.md"),
            revision: "rev".into(),
            title: "Образец \"А\"".into(),
            kind: "decision".into(),
            scope: "project".into(),
            snippet: format!("{}\\\nконец", "абв".repeat(id.len())),
            score,
        };
        let preferences = [hit("short", 0.0), hit("a-preference-long", 0.0)];
        let matches = [hit("match", 0.002), hit("m", 1.0)];
        for budget in 380..1050 {
            let mut actual = ContextResponse::new("учебный");
            let mut expected = serde_json::to_value(&actual).unwrap();
            for (key, hits) in [("preferences", &preferences), ("matches", &matches)] {
                for hit in hits {
                    expected[key].as_array_mut().unwrap().push(json!(hit));
                    if expected.to_string().len() > budget {
                        expected[key].as_array_mut().unwrap().pop();
                        expected["truncated"] = json!(true);
                    }
                }
            }
            actual
                .fill(preferences.to_vec(), matches.to_vec(), budget)
                .unwrap();
            assert_eq!(json!(actual), expected, "max_bytes={budget}");
        }
    }
}
