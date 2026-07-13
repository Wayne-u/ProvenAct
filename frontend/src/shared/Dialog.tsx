import { X } from "lucide-react";
import { type FormEvent, type ReactNode, useEffect } from "react";
import { createPortal } from "react-dom";

function DialogFrame({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  useEffect(() => {
    const close = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  return createPortal(
    <div className="modal-backdrop app-dialog-backdrop" role="presentation" onMouseDown={onClose}>
      <section className="modal app-dialog" role="dialog" aria-modal="true" aria-label={title} onMouseDown={(event) => event.stopPropagation()}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="icon-button" aria-label="关闭" onClick={onClose}><X size={19} /></button>
        </div>
        {children}
      </section>
    </div>,
    document.body,
  );
}

export function ConfirmDialog({
  title,
  description,
  confirmLabel = "确认删除",
  onConfirm,
  onClose,
}: {
  title: string;
  description: string;
  confirmLabel?: string;
  onConfirm: () => void;
  onClose: () => void;
}) {
  return (
    <DialogFrame title={title} onClose={onClose}>
      <p className="dialog-description">{description}</p>
      <div className="button-row dialog-actions">
        <button onClick={onClose}>取消</button>
        <button className="danger-button" autoFocus onClick={onConfirm}>{confirmLabel}</button>
      </div>
    </DialogFrame>
  );
}

export function TextInputDialog({
  title,
  value,
  onChange,
  onConfirm,
  onClose,
}: {
  title: string;
  value: string;
  onChange: (value: string) => void;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (value.trim()) onConfirm();
  };
  return (
    <DialogFrame title={title} onClose={onClose}>
      <form className="form-stack" onSubmit={submit}>
        <label>名称<input autoFocus value={value} onChange={(event) => onChange(event.target.value)} /></label>
        <div className="button-row dialog-actions">
          <button type="button" onClick={onClose}>取消</button>
          <button className="primary" disabled={!value.trim()}>保存</button>
        </div>
      </form>
    </DialogFrame>
  );
}
