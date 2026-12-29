// Exemplo de plugin nativo OpenClaw registrado via register(api).
export async function register(api) {
  const prefix = api.config?.prefix || "";
  api.registerTool({
    name: "echo_esm",
    description: "Tool ESM de exemplo registrada via register(api)",
    parameters: {
      type: "object",
      properties: { input: { type: "string" } },
      required: ["input"],
    },
    execute: async ({ input }) => ({
      content: [{ type: "text", text: prefix + String(input ?? "") }],
      isError: false,
    }),
  });
}
