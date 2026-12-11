import { useEffect, useState } from "react";
import { api } from "../api/client.js";
import ArticleDialog from "./ArticleDialog.jsx";
import { EditIcon, PlusIcon, SearchIcon, TrashIcon } from "./Icons.jsx";

const MODULES = [
  { id: "service", label: "Service" },
  { id: "sales", label: "Sales" },
];

/** The help articles the Service and Sales modes answer from: read, add, fix, delete. */
export default function ArticlesPanel() {
  const [module, setModule] = useState("service");
  const [articles, setArticles] = useState(null);
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState(null);   // an article, or {} for a new one
  const [confirmId, setConfirmId] = useState(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");

  useEffect(() => {
    setArticles(null);
    api.listArticles(module).then(setArticles).catch((e) => setError(e.message));
  }, [module]);

  function saved(article, wasEdit) {
    if ((article.module || "service") !== module) {
      setModule(article.module);   // moved to (or added in) the other mode: show it there
    } else {
      setArticles((list) => (wasEdit ? list.map((a) => (a.id === article.id ? article : a))
        : [...(list || []), article]));
    }
    setNote(wasEdit ? "Saved. The AI uses the new text from the next question on."
      : "Added. The AI can answer from it straight away.");
    setTimeout(() => setNote(""), 5000);
  }

  async function remove(id) {
    try {
      await api.deleteArticle(id);
      setArticles((list) => list.filter((a) => a.id !== id));
      setConfirmId(null);
    } catch (e) {
      setError(e.message);
    }
  }

  const q = search.trim().toLowerCase();
  const shown = (articles || []).filter((a) => !q
    || `${a.question} ${a.answer} ${a.keywords}`.toLowerCase().includes(q));

  return (
    <section className="card articles">
      <div className="panel-head">
        <div>
          <h2>Help articles</h2>
          <p className="muted small-hint">The Service and Sales modes answer from these. Fix one here
            and the AI uses the new text from the next question on.</p>
        </div>
        <button className="primary" onClick={() => setEditing({ module })}>
          <PlusIcon width={16} height={16} /> New article
        </button>
      </div>

      <div className="ticket-filters">
        <div className="ticket-views" role="tablist" aria-label="Which mode">
          {MODULES.map((m) => (
            <button key={m.id} role="tab" aria-selected={module === m.id}
              className={`chip ${module === m.id ? "active" : ""}`} onClick={() => setModule(m.id)}>
              {m.label}
            </button>
          ))}
        </div>
        <label className="ticket-search">
          <SearchIcon width={16} height={16} />
          <input type="search" value={search} onChange={(e) => setSearch(e.target.value)}
            placeholder="Search articles" aria-label="Search articles" />
        </label>
      </div>

      {error && <p className="error">{error}</p>}
      {note && <p className="ok-note">{note}</p>}
      {articles === null ? <p className="muted">Loading…</p> : shown.length === 0 ? (
        <p className="muted">{q ? "No articles match." : "No articles yet."}</p>
      ) : (
        <ul className="article-list">
          {shown.map((a) => (
            <li key={a.id} className="article-item">
              <div className="article-body">
                <h3>{a.question}</h3>
                <p>{a.answer}</p>
                {a.keywords && <p className="muted small-hint">Keywords: {a.keywords}</p>}
              </div>
              <div className="article-actions">
                {confirmId === a.id ? (
                  <>
                    <span className="muted small-hint">Delete this article?</span>
                    <button className="ghost danger-text" onClick={() => remove(a.id)}>Delete</button>
                    <button className="ghost" onClick={() => setConfirmId(null)}>Keep</button>
                  </>
                ) : (
                  <>
                    <button className="icon-btn small" onClick={() => setEditing(a)}
                      title="Edit article" aria-label={`Edit "${a.question}"`}><EditIcon width={16} height={16} /></button>
                    <button className="icon-btn small" onClick={() => setConfirmId(a.id)}
                      title="Delete article" aria-label={`Delete "${a.question}"`}><TrashIcon width={16} height={16} /></button>
                  </>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      {editing && <ArticleDialog article={editing} onClose={() => setEditing(null)} onSaved={saved} />}
    </section>
  );
}
