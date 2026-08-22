import { useCallback, useEffect, useRef, useState } from "react";

export type AttachmentLifecycle = "queued" | "uploading" | "staged" | "claimed" | "prepared" | "unsupported" | "failed";

export interface AttachmentRef {
  attachment_id: string;
  name: string;
  media_type: string;
  byte_count: number;
  sha256_prefix?: string;
  kind?: string;
  state?: string;
  preview_available?: boolean;
  preview_url?: string | null;
  expires_at?: string | null;
}

export interface ManagedAttachment {
  clientId: string;
  file: File;
  status: AttachmentLifecycle;
  ref?: AttachmentRef;
  previewUrl?: string;
  progress: number;
  errorCode?: string;
}

interface UseAttachmentsOptions {
  maxCount?: number;
  maxTotalBytes?: number;
  upload?: (file: File, signal: AbortSignal, onProgress: (value: number) => void) => Promise<AttachmentRef>;
}

function id(): string {
  return globalThis.crypto?.randomUUID?.() ?? `attachment-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

/** Managed attachment lifecycle.  File bytes stay in the browser only until
 * the injected upload function returns a server-owned AttachmentRef. */
export function useAttachments({ maxCount = 4, maxTotalBytes = 40 * 1024 * 1024, upload }: UseAttachmentsOptions = {}) {
  const [attachments, setAttachments] = useState<ManagedAttachment[]>([]);
  const ref = useRef<ManagedAttachment[]>([]);
  const controllers = useRef(new Map<string, AbortController>());
  ref.current = attachments;

  const update = useCallback((clientId: string, patch: Partial<ManagedAttachment>) => {
    setAttachments((current) => current.map((item) => item.clientId === clientId ? { ...item, ...patch } : item));
  }, []);

  const enqueue = useCallback((files: Iterable<File>) => {
    const incoming: ManagedAttachment[] = [];
    let total = ref.current.reduce((sum, item) => sum + item.file.size, 0);
    for (const file of files) {
      if (!file.size || ref.current.length + incoming.length >= maxCount || total + file.size > maxTotalBytes) continue;
      total += file.size;
      incoming.push({
        clientId: id(), file, status: upload ? "uploading" : "queued", progress: 0,
        previewUrl: file.type.startsWith("image/") ? URL.createObjectURL(file) : undefined,
      });
    }
    if (!incoming.length) return;
    setAttachments((current) => [...current, ...incoming]);
    if (!upload) return;
    for (const item of incoming) {
      const controller = new AbortController();
      controllers.current.set(item.clientId, controller);
      void upload(item.file, controller.signal, (progress) => update(item.clientId, { progress }))
        .then((value) => update(item.clientId, { status: "staged", ref: value, progress: 1 }))
        .catch((error: unknown) => update(item.clientId, { status: "failed", errorCode: error instanceof Error ? error.message : "upload_failed" }))
        .finally(() => controllers.current.delete(item.clientId));
    }
  }, [maxCount, maxTotalBytes, update, upload]);

  const remove = useCallback((clientId: string) => {
    setAttachments((current) => {
      const target = current.find((item) => item.clientId === clientId);
      controllers.current.get(clientId)?.abort();
      controllers.current.delete(clientId);
      if (target?.previewUrl) URL.revokeObjectURL(target.previewUrl);
      return current.filter((item) => item.clientId !== clientId);
    });
  }, []);

  const clear = useCallback(() => {
    setAttachments((current) => {
      for (const controller of controllers.current.values()) controller.abort();
      controllers.current.clear();
      for (const item of current) if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
      return [];
    });
  }, []);

  useEffect(() => () => {
    for (const item of ref.current) if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
  }, []);

  return {
    attachments,
    enqueue,
    remove,
    clear,
    uploading: attachments.some((item) => item.status === "uploading"),
    refs: attachments.flatMap((item) => item.ref ? [item.ref] : []),
  };
}
