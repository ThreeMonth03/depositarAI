import type { Access } from "../src/api/endpoints";

export const privateAccess: Access = {
  mode: "private",
  principal: { kind: "private", id: null },
  access_verified: true,
  limits: { turns: null, window_seconds: null },
};

export const anonymousAccess: Access = {
  mode: "anonymous",
  principal: { kind: "guest", id: "c".repeat(64) },
  access_verified: true,
  limits: { turns: 20, window_seconds: 3600 },
};
