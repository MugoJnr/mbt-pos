import assert from "node:assert/strict";
import test from "node:test";
import { tillBannerModel, updateSessionCopy } from "./update-session.ts";

test("a stale completed 3.1.121 download does not hide published 3.1.122", () => {
  const banner = tillBannerModel({
    state: "available",
    available_version: "3.1.122",
    action: "An admin can install this update from the dashboard.",
    till_download: {
      state: "complete",
      percent: 100,
      version: "3.1.121",
      message: "Ready to install.",
    },
  });
  assert.equal(banner.staleDownload, true);
  assert.equal(banner.version, "3.1.122");
  assert.equal(banner.state, "available");
  const view = updateSessionCopy(banner.state, banner.version, banner.percent, banner.detail);
  assert.equal(view.title, "Update v3.1.122 found");
  assert.notEqual(view.title, "v3.1.121 is ready");
});

test("download progress is shown only for the newest available version", () => {
  const banner = tillBannerModel({
    state: "available",
    available_version: "3.1.122",
    till_download: {
      state: "downloading",
      percent: 40,
      version: "3.1.122",
      message: "You can keep selling.",
    },
  });
  assert.equal(banner.staleDownload, false);
  assert.equal(banner.version, "3.1.122");
  assert.equal(banner.state, "downloading");
  const view = updateSessionCopy(banner.state, banner.version, banner.percent, banner.detail);
  assert.equal(view.title, "Downloading v3.1.122");
  assert.equal(view.percent, 40);
});

test("a matching ready download still offers the newest installer", () => {
  const banner = tillBannerModel({
    state: "available",
    available_version: "3.1.122",
    till_download: {
      state: "complete",
      percent: 100,
      version: "3.1.122",
      message: "Ready to install.",
    },
  });
  const view = updateSessionCopy(banner.state, banner.version, banner.percent, banner.detail);
  assert.equal(view.title, "v3.1.122 is ready");
});
