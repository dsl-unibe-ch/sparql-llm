import {Accessor, createSignal, Setter} from "solid-js";

import {getEditorUrl, queryLinkLabels} from "./utils";

type Links = {
  url: string;
  label: string;
  title: string;
};

type Step = {
  node_id: string;
  label: string;
  details: string; // Details about the step as markdown string
  substeps?: {label: string; details: string}[];
  // Marks the single collapsible "what the agent did" step. Every tool call in a
  // turn folds into this one step instead of adding a pill (and a message
  // bubble) of its own.
  isActivity?: boolean;
};

/** Tokens spent on the request that produced an answer, summed over its LLM calls.
 *
 * The token fields are null when the provider reported no counts at all.
 */
export type Usage = {
  calls: number;
  unreported_calls: number;
  input_tokens: number | null;
  output_tokens: number | null;
  reasoning_tokens: number | null;
};

export type Message = {
  role: "assistant" | "user";
  content: Accessor<string>;
  setContent: Setter<string>;
  steps: Accessor<Step[]>;
  setSteps: Setter<Step[]>;
  links: Accessor<Links[]>;
  setLinks: Setter<Links[]>;
  usage: Accessor<Usage | null>;
  setUsage: Setter<Usage | null>;
};

/** A message as plain data: what a saved conversation stores and feedback sends. */
export type StoredMessage = {
  role: "assistant" | "user";
  content: string;
  steps: Step[];
  links: Links[];
  usage?: Usage | null;
};

function newMessage(
  role: "assistant" | "user",
  text = "",
  initialSteps: Step[] = [],
  initialLinks: Links[] = [],
  initialUsage: Usage | null = null,
) {
  const [content, setContent] = createSignal(text);
  const [steps, setSteps] = createSignal<Step[]>(initialSteps);
  const [links, setLinks] = createSignal<Links[]>(initialLinks);
  const [usage, setUsage] = createSignal<Usage | null>(initialUsage);
  const msg: Message = {content, setContent, steps, setSteps, role, links, setLinks, usage, setUsage};
  return msg;
}

export class ChatState {
  apiUrl: string;
  apiKey: string;
  model: string;
  naturalLanguageOnly: boolean;
  /** Where "Run or edit the query" opens the query; empty for the default editor. */
  editorUrl: string;
  sessionId: string;
  messages: Accessor<Message[]>;
  setMessages: Setter<Message[]>;
  abortController: AbortController;
  onMessageUpdate: () => void;

  constructor({
    apiUrl = "",
    apiKey = "",
    model = "",
    naturalLanguageOnly = false,
    editorUrl = "",
  }: {
    apiUrl?: string;
    apiKey?: string;
    model?: string;
    naturalLanguageOnly?: boolean;
    editorUrl?: string;
  }) {
    this.apiUrl = apiUrl;
    this.apiKey = apiKey;
    this.model = model;
    this.naturalLanguageOnly = naturalLanguageOnly;
    this.editorUrl = editorUrl;
    // Generate a unique session ID for this conversation (used by Langfuse to group multi-turn conversations)
    this.sessionId = crypto.randomUUID();

    const [messages, setMessages] = createSignal<Message[]>([]);
    this.messages = messages;
    this.setMessages = setMessages;
    this.abortController = new AbortController();
    this.onMessageUpdate = () => {};
  }

  abortRequest = () => {
    this.abortController.abort();
    this.abortController = new AbortController();
  };

  resetSession = () => {
    this.sessionId = crypto.randomUUID();
    this.setMessages([]);
  };

  lastMsg = () => this.messages()[this.messages().length - 1];

  scrollToInput = () => {};

  appendMessage = (msgContent: string, role: "assistant" | "user" = "assistant") => {
    this.setMessages(messages => [...messages, newMessage(role, msgContent)]);
  };

  /** The chat as plain data, as it is saved to the history and sent with feedback. */
  serialize = (): StoredMessage[] =>
    this.messages().map(msg => ({
      role: msg.role,
      content: msg.content(),
      steps: msg.steps(),
      links: msg.links(),
      usage: msg.usage(),
    }));

  /** Show a saved chat in place of the current one; it then continues under its own id. */
  loadConversation = (id: string, messages: StoredMessage[]) => {
    this.sessionId = id;
    this.beginTurn();
    this.setMessages(
      messages.map(msg => newMessage(msg.role, msg.content, msg.steps ?? [], msg.links ?? [], msg.usage ?? null)),
    );
  };

  appendContentToLastMsg = (newContent: string, newline: boolean = false) => {
    this.lastMsg().setContent(content => content + (newline ? "\n\n" : "") + newContent);
    this.onMessageUpdate();
  };

  appendStepToLastMsg = (
    node_id: string,
    label: string,
    details: string = "",
    substeps: {label: string; details: string}[] = [],
  ) => {
    this.lastMsg().setSteps(steps => [...steps, {node_id, label, details, substeps}]);
    this.scrollToInput();
    this.onMessageUpdate();
  };

  /** Number of tool calls folded into the current turn's activity step. */
  toolCallCount = 0;

  /** True when the visible prose predates the most recent tool result.
   *
   * Such prose is a draft the agent wrote before it had finished exploring, so
   * it is replaced *if* a later round speaks. It is not cleared on the spot:
   * when the agent's last act is a tool call and it never speaks again, that
   * draft is the only answer there is.
   */
  private draftSuperseded = false;

  /** Append streamed answer prose, dropping a draft the agent has moved past. */
  appendAnswerChunk = (newContent: string) => {
    const msg = this.lastMsg();
    if (!msg) return;
    if (this.draftSuperseded) {
      this.draftSuperseded = false;
      const draft = msg.content().trim();
      if (draft) {
        msg.setContent("");
        this.upsertActivityStep(
          `⏳ Searching the knowledge graph… (${this.toolCallCount})`,
          `**Earlier draft answer, replaced after further searching:**\n\n${draft}\n\n`,
        );
      }
    }
    this.appendContentToLastMsg(newContent);
  };

  /** Record one tool result into the turn's single collapsible activity step.
   *
   * No new message bubble is created. Any prose already on screen is marked as
   * superseded rather than removed — see `draftSuperseded`.
   */
  recordToolResult = (label: string, content: string) => {
    const msg = this.lastMsg();
    if (!msg) return;
    this.toolCallCount += 1;
    if (msg.content().trim()) this.draftSuperseded = true;
    const fence = fenceFor(content);
    this.upsertActivityStep(
      `⏳ Searching the knowledge graph… (${this.toolCallCount})`,
      `**${label}**\n\n${fence}\n${content}\n${fence}\n\n`,
    );
  };

  /** Create or update the turn's activity step, appending to its details. */
  upsertActivityStep = (label: string, detailsToAppend: string) => {
    this.lastMsg().setSteps(steps => {
      const idx = steps.findIndex(step => step.isActivity);
      if (idx === -1) {
        return [...steps, {node_id: "tools", label, details: detailsToAppend, substeps: [], isActivity: true}];
      }
      const next = [...steps];
      next[idx] = {...next[idx], label, details: next[idx].details + detailsToAppend};
      return next;
    });
    this.scrollToInput();
    this.onMessageUpdate();
  };

  /** Reset the per-turn activity bookkeeping before a new question is sent. */
  beginTurn = () => {
    this.toolCallCount = 0;
    this.draftSuperseded = false;
  };

  /** Settle the activity step once the turn is over, so it stops reading as live. */
  finishActivityStep = () => {
    const msg = this.lastMsg();
    if (!msg) return;
    const count = this.toolCallCount;
    this.toolCallCount = 0;
    this.draftSuperseded = false;
    if (count === 0) return;
    msg.setSteps(steps =>
      steps.map(step =>
        step.isActivity
          ? {...step, label: `🔎 ${count} search step${count === 1 ? "" : "s"} · click to inspect`}
          : step,
      ),
    );
    this.onMessageUpdate();
  };
}

/** A code fence longer than any backtick run in `text`, so fences inside it stay literal.
 *
 * Tool results carry their own ``` fences (SPARQL results come back as a fenced
 * JSON block), which a plain ``` wrapper would close early.
 */
export function fenceFor(text: string): string {
  const longest = Math.max(0, ...[...text.matchAll(/`+/g)].map(match => match[0].length));
  return "`".repeat(Math.max(3, longest + 1));
}

// Stream the agent's response to a question from our LangGraph API
export async function streamResponse(state: ChatState, question: string) {
  state.appendMessage(question, "user");
  state.beginTurn();
  // Query LangGraph through our custom API. The activity step is settled in a
  // finally so an aborted or failed turn does not leave a pill reading as if
  // the agent were still searching.
  try {
    await streamCustomLangGraph(state);
  } finally {
    state.finishActivityStep();
  }
}

async function processLangGraphChunk(state: ChatState, chunk: any) {
  if (chunk.event === "error") {
    throw new Error(`An error occurred. Please try again. ${chunk.data.error}: ${chunk.data.message}`);
  }
  // Token counts of the whole request, sent once at the end: they belong to the final answer
  if (chunk.event === "usage") {
    state.lastMsg()?.setUsage(chunk.data);
    return;
  }
  // Handle updates to the state (nodes that are retrieving stuff without querying the LLM usually)
  if (chunk.event === "updates") {
    for (const nodeId of Object.keys(chunk.data)) {
      const nodeData = chunk.data[nodeId];
      if (!nodeData) continue;
      if (nodeData.steps) {
        // Handle most generic steps output sent by the agent
        for (const step of nodeData.steps) {
          // Handle step specific to post-generation validation
          if (step.type === "recall") {
            // When `recall` is called, the model will re-generate the response, so we create a new message
            state.appendMessage("", "assistant");
          } else if (step.fixed_message) {
            // If the update contains a message with a fix
            state.lastMsg().setContent(step.fixed_message);
          }
          state.appendStepToLastMsg(nodeId, step.label, step.details, step.substeps);
        }
      }
      if (nodeData.structured_output) {
        // Special case to handle things extracted from output
        // Here we add links to open the SPARQL query in an editor
        if (nodeData.structured_output.sparql_query) {
          state.lastMsg().setLinks([
            {
              url: getEditorUrl(
                nodeData.structured_output.sparql_query,
                nodeData.structured_output.sparql_endpoint_url,
                nodeData.structured_output.sparql_request_method,
                state.editorUrl,
              ),
              ...queryLinkLabels,
            },
          ]);
        }
      }
    }
  }
  // Handle messages from the model
  if (chunk.event === "messages") {
    const [msg, metadata] = chunk.data;
    if (metadata.structured_output_format) return;
    if (msg.content && msg.type === "tool") {
      // If tool called by model
      const name = msg.name ? msg.name.replace(/_/g, " ").replace(/^\w/, (c: string) => c.toUpperCase()) : "Tool";
      const icon = msg.name.includes("resources") ? "📚" : msg.name.includes("execute") ? "📡" : "🔧";
      state.recordToolResult(`${icon} ${name}`, msg.content);
    } else if (msg.content === "</think>" && msg.type === "AIMessageChunk") {
      // Putting thinking process in a separate step
      state.appendContentToLastMsg(msg.content);
      state.appendStepToLastMsg(metadata.langgraph_node, "💭 Thought process", state.lastMsg().content());
      state.lastMsg().setContent("");
    } else if (msg.content && msg.type === "AIMessageChunk" && metadata.langgraph_node === "call_model") {
      // This will only stream response from the langgraph node "call_model"
      state.appendAnswerChunk(msg.content);
    }
  }
}

async function streamCustomLangGraph(state: ChatState) {
  const response = await fetch(`${state.apiUrl}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${state.apiKey}`,
    },
    signal: state.abortController.signal,
    body: JSON.stringify({
      messages: state.messages().map(({content, role}) => ({content: content(), role})),
      stream: true,
      session_id: state.sessionId,
      ...(state.model ? {model: state.model} : {}),
      natural_language_only: state.naturalLanguageOnly,
    }),
  });

  state.appendMessage("", "assistant");
  const reader = response.body?.getReader()!;
  const decoder = new TextDecoder("utf-8");
  let buffer = ""; // Buffer for incomplete chunks
  // Iterate stream response
  while (true) {
    if (reader) {
      const {value, done} = await reader.read();
      if (done) break;
      const chunkStr = decoder.decode(value, {stream: true});
      buffer += chunkStr;
      let lines = buffer.split("\n");
      // Keep the last line if it's incomplete
      buffer = lines.pop() || "";
      for (const line of lines.filter(line => line.trim() !== "")) {
        if (line === "data: [DONE]") return;
        if (line.startsWith("data: ")) {
          try {
            const json = JSON.parse(line.substring(6));
            processLangGraphChunk(state, json);
          } catch (e) {
            console.log("Error parsing line", e, line);
          }
        }
      }
    }
  }
}

/** One line under an answer saying how many LLM calls and tokens it took. */
export function formatUsage(usage: Usage): string {
  const calls = `${usage.calls} LLM call${usage.calls === 1 ? "" : "s"}`;
  if (usage.input_tokens === null || usage.output_tokens === null) {
    return `${calls} · token usage not reported by the provider`;
  }
  const n = (value: number) => value.toLocaleString("en-US");
  let line = `${calls} · ${n(usage.input_tokens)} input / ${n(usage.output_tokens)} output tokens`;
  if (usage.reasoning_tokens) line += ` (${n(usage.reasoning_tokens)} reasoning)`;
  if (usage.unreported_calls)
    line += ` · ${usage.unreported_calls} call${usage.unreported_calls === 1 ? "" : "s"} not counted`;
  return line;
}
