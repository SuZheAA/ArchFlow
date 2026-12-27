import { defineConfig } from "vite";

export default defineConfig({
  preview: {
    host: "127.0.0.1", port: 4173, strictPort: true, cors: false,
    proxy: {
      "^/api/": {
        target: "http://127.0.0.1:8787", timeout: 4000,
        configure(proxy) {
          // 只标记本机代理确知的连接拒绝。普通后端响应不能代发这个标记。
          proxy.on("proxyRes", response => {
            delete response.headers["x-archflow-proxy"];
          });
          proxy.on("error", (error, request, response) => {
            if (request.url === "/api/health" && error.code === "ECONNREFUSED" &&
                response?.setHeader && !response.headersSent && !response.destroyed)
              response.setHeader("X-ArchFlow-Proxy", "refused");
          });
        }
      }
    }
  }
});
