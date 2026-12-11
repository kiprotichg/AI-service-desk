import { useState } from "react";
import { api } from "../api/client.js";
import Dialog from "./Dialog.jsx";

/**
 * Add or edit a help article: the Service and Sales modes answer from these.
 * article: an existing one to edit, or {question, answer, module} to start a new one from.
 */
export default function ArticleDialog({ article = {}, onClose, onSaved }) {
  const editing = Boolean(article.id);
  const [question, setQuestion] = useState(article.question || "");
  const [answer, setAnswer] = useState(article.answer || "");
  const [keywords, setKeywords] = useState(article.keywords || "");
  const [module, setModule] = useState(article.module === "sales" ? "sales" : "service");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function save(e) {
    e.preventDefault();
    if (!question.trim() || !answer.trim()) {
      setError("Write the question and the answer.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const body = { question: question.trim(), answer: answer.trim(), keywords: keywords.trim(), module };
      const saved = editing ? await api.updateArticle(article.id, body) : await api.createArticle(body);
      onSaved?.(saved, editing);
      onClose();
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <Dialog title={editing ? "Edit help article" : "New help article"} onClose={onClose}
      className="article-dialog">
      <form className="article-form" onSubmit={save}>
        <label>
          <span>Question, as people ask it</span>
          <input value={question} maxLength={300} onChange={(e) => setQuestion(e.target.value)}
            placeholder="e.g. How do I add spare parts to a job card?" />
        </label>
        <label>
          <span>Answer</span>
          <textarea value={answer} rows={8} onChange={(e) => setAnswer(e.target.value)}
            placeholder="The steps, in plain words. The AI answers from this." />
        </label>
        <div className="article-row">
          <label>
            <span>Keywords (comma separated)</span>
            <input value={keywords} maxLength={300} onChange={(e) => setKeywords(e.target.value)}
              placeholder="spare parts, job card, stock" />
          </label>
          <label>
            <span>Used by</span>
            <select value={module} onChange={(e) => setModule(e.target.value)}>
              <option value="service">Service mode</option>
              <option value="sales">Sales mode</option>
            </select>
          </label>
        </div>
        <p className="muted small-hint">Keywords help the AI find this article: add the words people
          use when they ask about it.</p>
        {error && <p className="error">{error}</p>}
        <div className="dialog-actions">
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
          <button className="primary" disabled={busy}>{busy ? "Saving…" : editing ? "Save" : "Add article"}</button>
        </div>
      </form>
    </Dialog>
  );
}
