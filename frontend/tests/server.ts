// Stands in for the backend: answers with what the real one said about its demo patients (tests/answers.json).
import saved from "./answers.json";

export type Role = "admin" | "senior" | "junior" | "nurse";
type Answer = { status: number; body: any };
type Call = { method: string; path: string; body: any; headers: Headers };
type Reply = Answer | ((call: Call) => Answer | Promise<Answer>);

const answers = saved as unknown as Record<string, Record<string, [number, any]>>;
const copy = <T,>(value: T): T => (value === undefined ? value : JSON.parse(JSON.stringify(value)));

class Server {
  role: Role = "senior";
  calls: Call[] = [];
  /** GET paths a page asked for that have no saved answer. */
  missing: string[] = [];
  private replies = new Map<string, Reply>();

  reset() {
    this.role = "senior";
    this.calls = [];
    this.missing = [];
    this.replies.clear();
  }

  /** Replaces the answer to one request: on("POST /tasks", { ok: true }). A path without its query matches any query. */
  on(request: string, body: any, status = 200) {
    this.replies.set(request, typeof body === "function" ? body : { status, body });
  }

  /** The saved answer to a GET, to change before giving it back with on(). */
  saved(path: string, role: string = this.role): any {
    const found = answers[role]?.[path] ?? answers.shared[path];
    if (!found) throw new Error(`No saved answer for ${path}`);
    return copy(found[1]);
  }

  writes(method = "") {
    return this.calls.filter((call) => call.method !== "GET" && (!method || call.method === method));
  }

  sent(request: string) {
    return this.calls.filter((call) => `${call.method} ${call.path}` === request || `${call.method} ${call.path.split("?")[0]}` === request);
  }

  private async answer(call: Call): Promise<Answer> {
    const bare = call.path.split("?")[0];
    const reply = this.replies.get(`${call.method} ${call.path}`) ?? this.replies.get(`${call.method} ${bare}`);
    if (typeof reply === "function") return reply(call);
    if (reply) return reply;
    if (call.method !== "GET") return { status: 200, body: { ok: true } };
    if (/^\/documents\/[^/]+\/image$/.test(bare)) return { status: 200, body: "picture" };
    const found = answers[this.role]?.[call.path] ?? answers.shared[call.path];
    if (found) return { status: found[0], body: found[1] };
    this.missing.push(call.path);
    return { status: 404, body: { detail: "Not found" } };
  }

  fetch = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const path = String(input).replace(/^\/api/, "");
    let body: any = init.body;
    if (typeof body === "string") body = JSON.parse(body);
    const call = { method: (init.method || "GET").toUpperCase(), path, body, headers: new Headers(init.headers) };
    this.calls.push(call);
    const { status, body: result } = await this.answer(call);
    return new Response(status === 204 ? null : JSON.stringify(result), { status, headers: { "Content-Type": "application/json" } });
  };
}

export const server = new Server();
