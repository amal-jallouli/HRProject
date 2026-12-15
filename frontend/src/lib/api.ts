/**
 * Client HTTP minimal vers l'API FastAPI.
 * L'URL de base provient de la variable d'environnement NEXT_PUBLIC_API_URL.
 */

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type HealthResponse = {
  status: string;
  service: string;
  version: string;
  environment: string;
  dependencies?: Record<string, string>;
};

/** Erreur levée lorsqu'une requête API échoue. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type RequestOptions = {
  method?: string;
  headers?: Record<string, string>;
  body?: string;
};

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await fetch(`${API_URL}${path}`, {
    method: options.method ?? "GET",
    headers: { "Content-Type": "application/json", ...options.headers },
    body: options.body,
    cache: "no-store",
  });

  if (!response.ok) {
    throw new ApiError(`Requête échouée (${response.status})`, response.status);
  }

  return (await response.json()) as T;
}

/** Récupère l'état de santé du backend. */
export function getHealth(): Promise<HealthResponse> {
  return request<HealthResponse>("/api/v1/health");
}

/** Session visiteur anonyme (jeton envoyé dans l'en-tête X-Visitor-Token). */
export type VisitorSession = {
  token: string;
  session_id: string;
};

/** Source officielle citée par une réponse RAG. */
export type Source = {
  chunk_id: string;
  document_id: string;
  document_title: string;
  institution_code: string;
  section_title: string | null;
  page_start: number | null;
  page_end: number | null;
  score: number;
};

/** Réponse à une question posée au RAG avec sources officielles. */
export type RagAnswer = {
  reponse: string;
  intention: string | null;
  langue: string | null;
  profil: Record<string, unknown>;
  repli: boolean;
  modele: string;
  latence_s: number;
  found: boolean;
  sources: Source[];
};

/** Question posée au RAG. */
export type RagQuestion = {
  message: string;
  k?: number;
  institution_code?: string | null;
};

/** Crée une session visiteur (fournit le jeton X-Visitor-Token). */
export function createVisitorSession(): Promise<VisitorSession> {
  return request<VisitorSession>("/api/v1/visitor-sessions", { method: "POST" });
}

/** Pose une question au RAG et récupère la réponse avec ses sources. */
export function askRag(token: string, question: RagQuestion): Promise<RagAnswer> {
  return request<RagAnswer>("/api/v1/llm/answer", {
    method: "POST",
    headers: { "X-Visitor-Token": token },
    body: JSON.stringify(question),
  });
}
