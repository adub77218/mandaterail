// Server-side identity check for the Python API. Imports the generated helper; do not copy its internals.
import { getIdentity } from "./identity.js";

const chunks = [];
for await (const chunk of process.stdin) {
  chunks.push(chunk);
}
const headers = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
const identity = await getIdentity({ headers });
const safe = identity.verified
  ? {
      verified: true,
      sub: identity.sub,
      kind: identity.kind,
      simulated: Boolean(identity.simulated),
    }
  : { verified: false, reason: identity.reason || "unverified" };
process.stdout.write(JSON.stringify(safe));
