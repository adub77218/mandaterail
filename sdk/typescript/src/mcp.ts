import { MandateClient } from "./client.js";
import { hashArgs } from "./hash.js";

export interface WrapMcpToolOptions {
  apiKey?: string;
  mandateId: string;
  estimatedUsd?: string;
  toolName?: string;
  baseUrl?: string;
  timeoutMs?: number;
  rail?: MandateClient;
}

export function wrapMcpTool<TArgs extends unknown[], TResult>(
  fn: (...args: TArgs) => Promise<TResult> | TResult,
  options: WrapMcpToolOptions,
): (...args: TArgs) => Promise<TResult> {
  const estimatedUsd = options.estimatedUsd ?? "0.01";
  const rail =
    options.rail ??
    new MandateClient({
      apiKey: options.apiKey ?? process.env.MANDATERAIL_API_KEY ?? "",
      mandateId: options.mandateId,
      baseUrl: options.baseUrl,
      timeoutMs: options.timeoutMs,
    });
  const name = options.toolName ?? fn.name ?? "mcp_tool";
  const venue = `mcp:${name}`;

  return async (...args: TArgs): Promise<TResult> => {
    const hold = await rail.authorize({
      estimatedUsd,
      venue,
      args,
      argsHash: hashArgs({ tool: name, args }),
      tool: name,
    });
    try {
      const result = await fn(...args);
      await rail.settle(hold.hold_id as string, estimatedUsd);
      return result;
    } catch (error) {
      await rail.release(hold.hold_id as string, "mcp_tool_error");
      throw error;
    }
  };
}
