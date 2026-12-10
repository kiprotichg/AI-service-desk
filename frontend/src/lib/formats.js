// Document formats the server can make (backend/app/services/documents.py).
export const FORMAT_LABELS = {
  pdf: "PDF document (.pdf)",
  docx: "Word document (.docx)",
  xlsx: "Excel workbook (.xlsx)",
  md: "Markdown (.md)",
  txt: "Plain text (.txt)",
};

/** True when the text has a Markdown table (| a | b |), so an Excel copy makes sense. */
export const hasTable = (text) => /^\s*\|.*\|.*\|\s*$/m.test(text || "");
