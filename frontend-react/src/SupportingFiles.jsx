import React, { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { api, saveDownload } from "./api.js";
import { Btn, ErrorNote } from "./atoms.jsx";
import { T } from "./theme.js";

export default function SupportingFiles({ caseUid }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [downloading, setDownloading] = useState(null);

  useEffect(() => {
    let active = true;
    api.supportingFiles(caseUid)
      .then((result) => { if (active) setData(result); })
      .catch((err) => { if (active) setError(err.detail || err.message); });
    return () => { active = false; };
  }, [caseUid]);

  async function download(fileId) {
    setDownloading(fileId);
    setError("");
    try {
      saveDownload(await api.downloadSupportingFile(caseUid, fileId));
    } catch (err) {
      setError(err.detail || err.message);
    } finally {
      setDownloading(null);
    }
  }

  return (
    <section aria-label="Supporting files" style={{ marginTop: 12, fontSize: 13 }}>
      <strong>Supporting files</strong>
      {error && <ErrorNote>{error}</ErrorNote>}
      {!data && !error && <div role="status">Loading supporting files…</div>}
      {data && !data.files.length && !data.unavailable_count && <div style={{ color: T.slate }}>No files attached.</div>}
      {!!data?.unavailable_count && <ErrorNote>{data.unavailable_count} attached {data.unavailable_count === 1 ? "file is" : "files are"} unavailable.</ErrorNote>}
      {data?.files.map((file) => (
        <div key={file.upload_id} style={{ display: "flex", gap: 8, alignItems: "center", justifyContent: "space-between", marginTop: 6 }}>
          <span style={{ overflowWrap: "anywhere" }}>{file.filename}</span>
          <Btn kind="quiet" disabled={downloading !== null} onClick={() => download(file.upload_id)}
            aria-label={`Download ${file.filename}`}>
            <Download size={14} style={{ marginRight: 5, verticalAlign: -2 }} />
            {downloading === file.upload_id ? "Downloading…" : "Download"}
          </Btn>
        </div>
      ))}
    </section>
  );
}
