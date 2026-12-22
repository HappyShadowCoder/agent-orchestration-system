import mermaid from "mermaid";
import { useEffect, useId, useState } from "react";

interface MermaidDiagramProps {
  chart: string;
}

let initialized = false;

export function MermaidDiagram({ chart }: MermaidDiagramProps) {
  const reactId = useId().replace(/:/g, "");
  const [svg, setSvg] = useState<string>("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!initialized) {
      mermaid.initialize({
        startOnLoad: false,
        theme: "dark",
        securityLevel: "strict",
        themeVariables: {
          background: "#0C0C0E",
          primaryColor: "#1A1A1F",
          primaryBorderColor: "#F97316",
          primaryTextColor: "#F5F5F4",
          lineColor: "#FB923C",
          secondaryColor: "#141417",
          tertiaryColor: "#141417",
          actorBkg: "#141417",
          actorBorder: "#F97316",
          actorTextColor: "#F5F5F4",
          actorLineColor: "#3F3F46",
          signalColor: "#FDBA74",
          signalTextColor: "#F5F5F4",
          noteBkgColor: "#1A1A1F",
          noteBorderColor: "#F59E0B",
          noteTextColor: "#FCD34D",
        },
      });
      initialized = true;
    }

    let cancelled = false;
    setError(null);
    mermaid
      .render(`aos-mermaid-${reactId}`, chart)
      .then((res) => {
        if (!cancelled) setSvg(res.svg);
      })
      .catch(() => {
        if (!cancelled) setError("Could not render diagram syntax; showing raw Mermaid source.");
      });

    return () => {
      cancelled = true;
    };
  }, [chart, reactId]);

  if (error) {
    return (
      <div className="space-y-2">
        <p className="text-[11px] text-[#8B8B95]">{error}</p>
        <pre className="rounded bg-[#0C0C0E] border border-[#26262C] p-2.5 text-[11px] overflow-x-auto text-[#FDBA74]">
          {chart}
        </pre>
      </div>
    );
  }

  return (
    <div
      className="overflow-x-auto bg-[#0C0C0E] p-3 rounded flex justify-center [&>svg]:max-w-full [&>svg]:h-auto"
      dangerouslySetInnerHTML={{ __html: svg }}
    />
  );
}
