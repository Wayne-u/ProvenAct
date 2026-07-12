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

export function FolderDeleteDialog({
  folderName,
  onClose,
  onChoose,
}: {
  folderName: string;
  onClose: () => void;
  onChoose: (mode: 'folder_only' | 'delete_index' | 'delete_data') => void;
}) {
  return (
    <DialogFrame title="删除文件夹" onClose={onClose}>
      <p className="dialog-description">
        请选择对「{folderName}」及其子文件夹中资料的处理方式。
      </p>
      <div className="dialog-actions folder-delete-actions">
        <button onClick={onClose}>取消</button>
        <button onClick={() => onChoose('delete_index')}>删除索引</button>
        <button className="danger-button" onClick={() => onChoose('delete_data')}>删除数据</button>
      </div>
    </DialogFrame>
  );
}

export function FolderDeleteCascadeDialog({
  folderName,
  mode,
  sharedCount,
  onClose,
  onKeepShared,
  onCascade,
}: {
  folderName: string;
  mode: 'folder_only' | 'delete_index' | 'delete_data';
  sharedCount: number;
  onClose: () => void;
  onKeepShared: () => void;
  onCascade: () => void;
}) {
  const actionText = mode === 'delete_index' ? '删除索引' : '删除数据';
  return (
    <DialogFrame title={`发现共享资料`} onClose={onClose}>
      <p className="dialog-description">
        「{folderName}」中有 {sharedCount} 份资料还属于其他文件夹。请选择处理方式。
      </p>
      <div className="dialog-actions folder-delete-actions">
        <button onClick={onClose}>取消</button>
        <button onClick={onKeepShared}>保留共享资料</button>
        <button className="danger-button" onClick={onCascade}>级联{actionText}</button>
      </div>
    </DialogFrame>
  );
}
