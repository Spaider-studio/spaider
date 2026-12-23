export interface ServerEvent {
  event: string;
  data: string;
}

/**
 * Reads server-sent events from text that arrives in pieces.
 *
 * An event ends with an empty line. A line break inside its data starts another
 * `data:` line, so the lines are joined again, and only the one space after the
 * colon belongs to the format. Returns a function that takes the next piece and
 * gives back the events that are complete.
 */
export function eventReader(): (piece: string) => ServerEvent[] {
  let rest = "";
  return (piece) => {
    const blocks = (rest + piece).split("\n\n");
    rest = blocks.pop() ?? "";
    return blocks.map((block) => {
      const found: ServerEvent = { event: "message", data: "" };
      const data: string[] = [];
      for (const line of block.split("\n")) {
        const colon = line.indexOf(":");
        const name = colon < 0 ? line : line.slice(0, colon);
        const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (name === "event") found.event = value;
        if (name === "data") data.push(value);
      }
      return { ...found, data: data.join("\n") };
    });
  };
}
