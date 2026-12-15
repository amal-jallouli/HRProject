"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { askRag, createVisitorSession, type Source } from "@/lib/api";

type ChatMessage =
  | { role: "user"; content: string }
  | { role: "assistant"; content: string; sources: Source[]; found: boolean };

function Sources({ sources }: { sources: Source[] }) {
  if (sources.length === 0) return null;
  return (
    <ul className="mt-2 space-y-1 border-t pt-2 text-xs text-muted-foreground">
      {sources.map((source) => (
        <li key={source.chunk_id}>
          <span className="font-medium text-foreground">{source.document_title}</span>
          {source.institution_code ? ` — ${source.institution_code}` : ""}
          {source.section_title ? ` · ${source.section_title}` : ""}
          {source.page_start ? ` · p.${source.page_start}` : ""}
        </li>
      ))}
    </ul>
  );
}

export default function ChatPage() {
  const [token, setToken] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  const startSession = useCallback(async (): Promise<string | null> => {
    try {
      const session = await createVisitorSession();
      setToken(session.token);
      setError(null);
      return session.token;
    } catch (err) {
      setToken(null);
      setError(err instanceof Error ? err.message : "Erreur inconnue");
      return null;
    }
  }, []);

  useEffect(() => {
    void startSession();
  }, [startSession]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const send = useCallback(async () => {
    const message = input.trim();
    if (!message || sending) return;
    setSending(true);
    setError(null);
    setMessages((prev) => [...prev, { role: "user", content: message }]);
    setInput("");

    const current = token ?? (await startSession());
    try {
      if (!current) return;
      const answer = await askRag(current, { message });
      setMessages((prev) => [
        ...prev,
        { role: "assistant", content: answer.reponse, sources: answer.sources, found: answer.found },
      ]);
    } catch {
      // Le jeton a peut-être expiré : nouvelle session puis un unique nouvel essai.
      const fresh = await startSession();
      try {
        if (!fresh) return;
        const answer = await askRag(fresh, { message });
        setMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            content: answer.reponse,
            sources: answer.sources,
            found: answer.found,
          },
        ]);
      } catch (retryError) {
        setError(retryError instanceof Error ? retryError.message : "Erreur inconnue");
      }
    } finally {
      setSending(false);
    }
  }, [input, sending, token, startSession]);

  return (
    <main className="container flex min-h-screen flex-col items-center py-16">
      <div className="flex w-full max-w-2xl flex-1 flex-col gap-4 rounded-lg border bg-card p-6 text-card-foreground shadow-sm">
        <header className="space-y-1">
          <h1 className="text-2xl font-semibold">Assistant SmartCampus AI</h1>
          <p className="text-sm text-muted-foreground">
            Posez une question : la réponse s&apos;appuie uniquement sur les documents officiels,
            qui sont cités en source.
          </p>
          {!token && <p className="text-xs text-muted-foreground">Initialisation de la session…</p>}
        </header>

        <div className="flex-1 space-y-3 overflow-y-auto">
          {messages.map((message, index) =>
            message.role === "user" ? (
              <div key={index} className="flex justify-end">
                <p className="max-w-[80%] rounded-lg bg-primary px-3 py-2 text-sm text-primary-foreground">
                  {message.content}
                </p>
              </div>
            ) : (
              <div key={index} className="flex justify-start">
                <div className="max-w-[85%] rounded-lg border bg-muted/40 px-3 py-2 text-sm">
                  <p>{message.content}</p>
                  {message.sources.length > 0 && <Sources sources={message.sources} />}
                </div>
              </div>
            ),
          )}
          {sending && <p className="text-sm text-muted-foreground">Recherche dans les documents…</p>}
          <div ref={bottomRef} />
        </div>

        {error && (
          <p className="text-sm text-destructive">
            API injoignable : {error}. Vérifiez que le backend tourne sur{" "}
            <code>NEXT_PUBLIC_API_URL</code>.
          </p>
        )}

        <form
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void send();
          }}
        >
          <input
            className="flex-1 rounded-md border bg-background px-3 py-2 text-sm outline-none focus-visible:ring-1 focus-visible:ring-ring"
            placeholder="Ex. : Quelles sont les conditions d'admission ?"
            value={input}
            maxLength={2000}
            onChange={(event) => setInput(event.target.value)}
            disabled={sending}
          />
          <Button type="submit" disabled={sending || input.trim().length === 0}>
            Envoyer
          </Button>
        </form>
      </div>
    </main>
  );
}
