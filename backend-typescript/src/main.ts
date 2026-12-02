/** The production entry point. */
import { appFromEnv, portFromEnv } from "./app-from-env.ts";

const port = portFromEnv(process.env);
const app = await appFromEnv(process.env);

async function stop(): Promise<void> {
  try {
    await app.close();
  } catch (error) {
    app.log.error(error, "Shutdown failed");
    process.exitCode = 1;
  }
}
for (const signal of ["SIGINT", "SIGTERM"] as const) process.once(signal, () => void stop());

await app.listen({ host: "0.0.0.0", port });
