import { createServer } from "vite";

export default async function startVite() {
  const server = await createServer({
    define: {
      __FLEETOPS_API_URL__: JSON.stringify("http://127.0.0.1:5187"),
    },
    server: {
      host: "127.0.0.1",
      port: 5187,
      strictPort: true,
    },
  });
  await server.listen();
  return async () => {
    await server.close();
  };
}
