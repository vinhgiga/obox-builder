export function fileUrl(pattern, id) {
  const marker = "%7Bfile_id%7D";
  const index = pattern.lastIndexOf(marker);
  return pattern.slice(0, index) + encodeURIComponent(id) + pattern.slice(index + marker.length);
}

export async function uploadFile(file, {
  request, urls, recordId, filename = file.name, uploadId,
  onUploadId, onProgress, failedMessage = "Upload failed.",
}) {
  let state;
  if (uploadId) {
    try {
      state = await request(fileUrl(urls.state, uploadId));
      if (state.attached || state.status === "failed" || state.size !== file.size) state = undefined;
    } catch (error) {
      if (error.status !== 404) throw error;
    }
  }
  if (!state) {
    state = await request(urls.create, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename, size: file.size, recordId }),
    });
    uploadId = state.id;
    await onUploadId?.(uploadId);
  }
  const appendUrl = fileUrl(urls.append, uploadId);
  const stateUrl = fileUrl(urls.state, uploadId);
  const chunkSize = state.chunkSize;
  let retries = 0;
  onProgress?.(state.offset);
  while (state.status === "pending") {
    const offset = state.offset;
    try {
      state = await request(appendUrl, {
        method: "PATCH",
        headers: { "Content-Type": "application/offset+octet-stream", "Upload-Offset": String(offset) },
        body: file.slice(offset, offset + chunkSize),
      });
      retries = 0;
    } catch (error) {
      if ((error.status && error.status < 500 && error.status !== 409) || ++retries > 2) throw error;
      state = await request(stateUrl);
    }
    onProgress?.(state.offset);
  }
  if (state.status !== "ready" || state.attached) throw new Error(failedMessage);
  return state;
}
