/** Same short lines as the till update strip. No install work happens here. */

export type UpdateSessionState =
  | "idle"
  | "available"
  | "downloading"
  | "verifying"
  | "complete"
  | "installing"
  | "waiting_idle"
  | "restarting"
  | "failed";

export type UpdateSessionView = {
  state: UpdateSessionState;
  title: string;
  detail: string;
  percent: number | null;
  bar: "hidden" | "busy" | "percent";
  visible: boolean;
};

function parseRelease(value: string): number[] | null {
  const text = String(value || "").trim().replace(/^[vV]/, "");
  if (!text) return null;
  const parts = text.split(".");
  if (parts.some((piece) => !/^\d+$/.test(piece))) return null;
  const numbers = parts.slice(0, 3).map((piece) => Number(piece));
  while (numbers.length < 3) numbers.push(0);
  return numbers;
}

function isOlderRelease(left: string, right: string): boolean {
  const a = parseRelease(left);
  const b = parseRelease(right);
  if (!a || !b) return false;
  for (let i = 0; i < 3; i += 1) {
    if (a[i] !== b[i]) return a[i] < b[i];
  }
  return false;
}

export type TillDownloadStatus = {
  state?: string;
  percent?: number | null;
  message?: string;
  version?: string;
};

export type TillUpdateStatus = {
  state?: string;
  message?: string;
  available_version?: string;
  action?: string;
  till_download?: TillDownloadStatus;
};

/** Banner state for the newest published release, never a stale older download. */
export function tillBannerModel(data: TillUpdateStatus | undefined) {
  const availableVersion = data?.available_version || "";
  const download = data?.till_download;
  const downloadVersion = download?.version || "";
  const staleDownload = Boolean(
    availableVersion && downloadVersion && isOlderRelease(downloadVersion, availableVersion),
  );
  const downloadState = staleDownload ? "idle" : (download?.state || "idle");
  const active = ["downloading", "verifying", "failed", "complete", "installing", "waiting_idle", "restarting", "requested"].includes(downloadState);
  const available = data?.state === "available" && !active;
  const state = active ? downloadState : available ? "available" : "idle";
  const version = (!staleDownload && downloadVersion) || availableVersion || "";
  const percent = staleDownload ? null : download?.percent;
  const detail = staleDownload
    ? (data?.action || "")
    : (download?.message || data?.action || "");
  return { state, version, percent, detail, downloadState, staleDownload, active, available };
}

export function updateSessionCopy(
  state: string,
  version = "",
  percent?: number | null,
  detail = "",
): UpdateSessionView {
  const ver = version ? `v${version}` : "the update";
  const pct = typeof percent === "number" && Number.isFinite(percent)
    ? Math.max(0, Math.min(100, Math.round(percent)))
    : null;
  if (state === "available") {
    return {
      state, title: `Update ${ver} found`,
      detail: "Download is starting. You can keep selling.",
      percent: null, bar: "busy", visible: true,
    };
  }
  if (state === "downloading") {
    return {
      state, title: `Downloading ${ver}`,
      detail: "You can keep selling.",
      percent: pct, bar: pct == null ? "busy" : "percent", visible: true,
    };
  }
  if (state === "verifying") {
    return {
      state: "verifying", title: "Checking the download",
      detail: "Almost ready.",
      percent: null, bar: "busy", visible: true,
    };
  }
  if (state === "complete") {
    return {
      state, title: `${ver} is ready`,
      detail: "Install it on the till. The till will close and reopen. Your sales stay.",
      percent: 100, bar: "percent", visible: true,
    };
  }
  if (state === "waiting_idle") {
    return {
      state, title: `${ver} is ready`,
      detail: (detail || "Waiting for the open sale to finish.").replace(/\s+/g, " ").slice(0, 120),
      percent: null, bar: "busy", visible: true,
    };
  }
  if (state === "restarting") {
    return {
      state, title: `Restarting ${ver}`,
      detail: "The till will reopen on this desktop.",
      percent: null, bar: "busy", visible: true,
    };
  }
  if (state === "installing") {
    return {
      state, title: `Installing ${ver}`,
      detail: "The till will close and reopen.",
      percent: null, bar: "busy", visible: true,
    };
  }
  if (state === "failed") {
    const line = (detail || "Try again.").replace(/\s+/g, " ").slice(0, 120);
    return {
      state: "failed", title: "Update did not finish",
      detail: line, percent: null, bar: "hidden", visible: true,
    };
  }
  return {
    state: "idle", title: "", detail: "", percent: null, bar: "hidden", visible: false,
  };
}
