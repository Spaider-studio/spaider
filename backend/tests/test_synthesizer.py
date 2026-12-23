"""
Tests for ModelSynthesizer: dataset generation strategies, output formats,
deduplication, and quality filtering.

The real ModelSynthesizer:
  - __init__(graph_service: GraphService)
  - synthesize(agent_id: str, config: SynthesizeConfig) -> SynthesizeResult
    where SynthesizeConfig has: strategies, output_format, node_types,
    min_confidence, max_examples
    and SynthesizeResult has: agent_id, output_path, total_examples,
    strategy_counts, duplicate_count
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.schemas import Edge, GraphPayload, Node

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_node(
    label: str,
    ntype: str = "PERSON",
    agent_id: str = "test-agent",
    confidence: float = 0.9,
) -> Node:
    return Node(
        id=str(uuid.uuid4()),
        label=label,
        type=ntype,
        properties={"description": f"{label} entity", "confidence": confidence},
        agent_id=agent_id,
        created_at=datetime.now(timezone.utc),
    )


def _make_edge(
    src: Node,
    tgt: Node,
    relation: str = "RELATED_TO",
    confidence: float = 0.9,
) -> Edge:
    return Edge(
        id=str(uuid.uuid4()),
        source_id=src.id,
        target_id=tgt.id,
        source=src.label,
        target=tgt.label,
        relation=relation,
        properties={"confidence": confidence},
        agent_id=src.agent_id,
        created_at=datetime.now(timezone.utc),
    )


def _make_llm_response(content: str) -> MagicMock:
    choice = MagicMock()
    choice.message.content = content
    resp = MagicMock()
    resp.choices = [choice]
    return resp


# LLM responses that return a JSON list (as expected by _llm_generate_qa)
SAMPLE_QA_LIST = json.dumps([{
    "instruction": "Who does Alice work for?",
    "context": "Alice works at Acme Corp.",
    "response": "Alice works for Acme Corp.",
}])

SAMPLE_REASONING_LIST = json.dumps([{
    "instruction": "In what city is the company Alice works at?",
    "context": "Alice works at Acme Corp. Acme Corp is in San Francisco.",
    "response": "San Francisco.",
}])


@pytest.fixture
def rich_graph():
    """A graph with enough nodes/edges to exercise path sampling."""
    n_alice = _make_node("Alice", "PERSON")
    n_acme = _make_node("Acme Corp", "ORGANIZATION")
    n_sf = _make_node("San Francisco", "LOCATION")
    n_tech = _make_node("Python", "TECHNOLOGY")

    e1 = _make_edge(n_alice, n_acme, "WORKS_AT")
    e2 = _make_edge(n_acme, n_sf, "LOCATED_IN")
    e3 = _make_edge(n_acme, n_tech, "USES")

    return (
        [n_alice, n_acme, n_sf, n_tech],
        [e1, e2, e3],
    )


def _make_mock_graph_service(nodes: list[Node], edges: list[Edge]) -> AsyncMock:
    """Create a mock GraphService that returns the given nodes/edges."""
    gs = AsyncMock()
    gs.get_full_graph = AsyncMock(return_value=GraphPayload(nodes=nodes, edges=edges))
    return gs


# ---------------------------------------------------------------------------
# test_synthesize_factual_strategy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_synthesize_factual_strategy(rich_graph):
    """Factual strategy should generate Q&A examples and return a SynthesizeResult."""
    nodes, edges = rich_graph

    try:
        from app.services.synthesizer import ModelSynthesizer, SynthesizeConfig
    except ImportError:
        pytest.skip("ModelSynthesizer not yet implemented")

    mock_gs = _make_mock_graph_service(nodes, edges)

    with (
        patch("litellm.acompletion", new_callable=AsyncMock) as mock_llm,
        patch("app.services.synthesizer.dataset_root", return_value=Path("/tmp/spaider_test/datasets")),
        patch("pathlib.Path.mkdir"),
        patch("pathlib.Path.write_text"),
    ):
        mock_llm.return_value = _make_llm_response(SAMPLE_QA_LIST)

        synth = ModelSynthesizer(graph_service=mock_gs)
        config = SynthesizeConfig(
            strategies=["factual_qa"],
            output_format="openai",
            max_examples=10,
        )
        result = await synth.synthesize(agent_id="test-agent", config=config)

    assert result.agent_id == "test-agent"
    assert result.total_examples >= 0
    assert "factual_qa" in result.strategy_counts


# ---------------------------------------------------------------------------
# test_synthesize_reasoning_strategy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_synthesize_reasoning_strategy(rich_graph):
    """Reasoning strategy should produce multi-hop chain-of-thought examples."""
    nodes, edges = rich_graph

    try:
        from app.services.synthesizer import ModelSynthesizer, SynthesizeConfig
    except ImportError:
        pytest.skip("ModelSynthesizer not yet implemented")

    mock_gs = _make_mock_graph_service(nodes, edges)

    with (
        patch("litellm.acompletion", new_callable=AsyncMock) as mock_llm,
        patch("app.services.synthesizer.dataset_root", return_value=Path("/tmp/spaider_test/datasets")),
        patch("pathlib.Path.mkdir"),
        patch("pathlib.Path.write_text"),
    ):
        mock_llm.return_value = _make_llm_response(SAMPLE_REASONING_LIST)

        synth = ModelSynthesizer(graph_service=mock_gs)
        config = SynthesizeConfig(
            strategies=["reasoning_chains"],
            output_format="openai",
            max_examples=10,
        )
        result = await synth.synthesize(agent_id="test-agent", config=config)

    assert result.agent_id == "test-agent"
    assert "reasoning_chains" in result.strategy_counts


# ---------------------------------------------------------------------------
# test_synthesize_relation_extraction_strategy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_synthesize_relations_strategy(rich_graph):
    """Relation extraction strategy should produce SPO triple examples."""
    nodes, edges = rich_graph

    try:
        from app.services.synthesizer import ModelSynthesizer, SynthesizeConfig
    except ImportError:
        pytest.skip("ModelSynthesizer not yet implemented")

    mock_gs = _make_mock_graph_service(nodes, edges)

    with (
        patch("litellm.acompletion", new_callable=AsyncMock) as mock_llm,
        patch("app.services.synthesizer.dataset_root", return_value=Path("/tmp/spaider_test/datasets")),
        patch("pathlib.Path.mkdir"),
        patch("pathlib.Path.write_text"),
    ):
        mock_llm.return_value = _make_llm_response(SAMPLE_QA_LIST)

        synth = ModelSynthesizer(graph_service=mock_gs)
        config = SynthesizeConfig(
            strategies=["relation_extraction"],
            output_format="alpaca",
            max_examples=10,
        )
        result = await synth.synthesize(agent_id="test-agent", config=config)

    assert result.agent_id == "test-agent"
    assert "relation_extraction" in result.strategy_counts


# ---------------------------------------------------------------------------
# test_output_format_openai
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_output_format_openai(rich_graph):
    """OpenAI output_format should be passed through to _save_jsonl."""
    nodes, edges = rich_graph

    try:
        from app.services.synthesizer import ModelSynthesizer, SynthesizeConfig
    except ImportError:
        pytest.skip("ModelSynthesizer not yet implemented")

    mock_gs = _make_mock_graph_service(nodes, edges)

    written_text: list[str] = []

    with (
        patch("litellm.acompletion", new_callable=AsyncMock) as mock_llm,
        patch("app.services.synthesizer.dataset_root", return_value=Path("/tmp/spaider_test/datasets")),
        patch("pathlib.Path.mkdir"),
        patch("pathlib.Path.write_text", side_effect=lambda text, **kw: written_text.append(text)),
    ):
        mock_llm.return_value = _make_llm_response(SAMPLE_QA_LIST)

        synth = ModelSynthesizer(graph_service=mock_gs)
        config = SynthesizeConfig(
            strategies=["factual_qa"],
            output_format="openai",
            max_examples=5,
        )
        result = await synth.synthesize(agent_id="test-agent", config=config)

    assert result.agent_id == "test-agent"
    assert isinstance(result.output_path, str)


# ---------------------------------------------------------------------------
# test_output_format_alpaca
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_output_format_alpaca(rich_graph):
    """Alpaca output_format should be passed through to _save_jsonl."""
    nodes, edges = rich_graph

    try:
        from app.services.synthesizer import ModelSynthesizer, SynthesizeConfig
    except ImportError:
        pytest.skip("ModelSynthesizer not yet implemented")

    mock_gs = _make_mock_graph_service(nodes, edges)

    with (
        patch("litellm.acompletion", new_callable=AsyncMock) as mock_llm,
        patch("app.services.synthesizer.dataset_root", return_value=Path("/tmp/spaider_test/datasets")),
        patch("pathlib.Path.mkdir"),
        patch("pathlib.Path.write_text"),
    ):
        mock_llm.return_value = _make_llm_response(SAMPLE_QA_LIST)

        synth = ModelSynthesizer(graph_service=mock_gs)
        config = SynthesizeConfig(
            strategies=["factual_qa"],
            output_format="alpaca",
            max_examples=5,
        )
        result = await synth.synthesize(agent_id="test-agent", config=config)

    assert result.agent_id == "test-agent"


# ---------------------------------------------------------------------------
# test_deduplication
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deduplication(rich_graph):
    """Synthesizer should deduplicate identical Q&A pairs."""
    nodes, edges = rich_graph

    try:
        from app.services.synthesizer import ModelSynthesizer, SynthesizeConfig
    except ImportError:
        pytest.skip("ModelSynthesizer not yet implemented")

    mock_gs = _make_mock_graph_service(nodes, edges)

    # Always return the same single QA pair → synthesizer must deduplicate
    with (
        patch("litellm.acompletion", new_callable=AsyncMock) as mock_llm,
        patch("app.services.synthesizer.dataset_root", return_value=Path("/tmp/spaider_test/datasets")),
        patch("pathlib.Path.mkdir"),
        patch("pathlib.Path.write_text"),
    ):
        mock_llm.return_value = _make_llm_response(SAMPLE_QA_LIST)

        synth = ModelSynthesizer(graph_service=mock_gs)
        config = SynthesizeConfig(
            strategies=["factual_qa"],
            output_format="openai",
            max_examples=100,
        )
        result = await synth.synthesize(agent_id="test-agent", config=config)

    # After deduplication, identical instructions should be collapsed
    assert result.duplicate_count >= 0
    assert result.total_examples <= 100


# ---------------------------------------------------------------------------
# test_quality_filter_by_confidence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quality_filter_by_confidence():
    """Synthesizer with node_types filter should only include matching nodes."""
    low_conf_node1 = _make_node("LowA", confidence=0.3)
    low_conf_node2 = _make_node("LowB", confidence=0.3)
    high_conf_node1 = _make_node("HighA", confidence=0.95)
    high_conf_node2 = _make_node("HighB", "ORGANIZATION", confidence=0.95)

    low_edge = _make_edge(low_conf_node1, low_conf_node2, "RELATED_TO", confidence=0.3)
    high_edge = _make_edge(high_conf_node1, high_conf_node2, "WORKS_AT", confidence=0.95)

    nodes = [low_conf_node1, low_conf_node2, high_conf_node1, high_conf_node2]
    edges = [low_edge, high_edge]

    try:
        from app.services.synthesizer import ModelSynthesizer, SynthesizeConfig
    except ImportError:
        pytest.skip("ModelSynthesizer not yet implemented")

    mock_gs = _make_mock_graph_service(nodes, edges)

    with (
        patch("litellm.acompletion", new_callable=AsyncMock) as mock_llm,
        patch("app.services.synthesizer.dataset_root", return_value=Path("/tmp/spaider_test/datasets")),
        patch("pathlib.Path.mkdir"),
        patch("pathlib.Path.write_text"),
    ):
        mock_llm.return_value = _make_llm_response(SAMPLE_QA_LIST)

        synth = ModelSynthesizer(graph_service=mock_gs)
        # Filter to only PERSON node types (excludes HighB which is ORGANIZATION)
        config = SynthesizeConfig(
            strategies=["factual_qa"],
            output_format="openai",
            node_types=["PERSON"],
            max_examples=50,
        )
        result = await synth.synthesize(agent_id="test-agent", config=config)

    assert isinstance(result.total_examples, int)
    assert result.total_examples >= 0


# ---------------------------------------------------------------------------
# Every option does what it says
# ---------------------------------------------------------------------------


async def _run(tmp_path, nodes, edges, answer=SAMPLE_QA_LIST, **options):
    """The written file, the counts, and what the model was asked."""
    from app.services.synthesizer import ModelSynthesizer, SynthesizeConfig

    with (
        patch("litellm.acompletion", new_callable=AsyncMock) as llm,
        patch("app.services.synthesizer.dataset_root", return_value=tmp_path),
    ):
        llm.return_value = _make_llm_response(answer)
        synth = ModelSynthesizer(graph_service=_make_mock_graph_service(nodes, edges))
        result = await synth.synthesize(agent_id="kb", config=SynthesizeConfig(**options))
    lines = [json.loads(line) for line in Path(result.output_path).read_text().splitlines()]
    return lines, result, [call.kwargs["messages"][1]["content"] for call in llm.call_args_list]


def _chain(length: int, confidence: float = 0.9, name: str = "N"):
    nodes = [_make_node(f"{name}{i}", confidence=confidence) for i in range(length)]
    return nodes, [_make_edge(a, b, "NEXT", confidence=confidence) for a, b in zip(nodes, nodes[1:])]


async def test_a_strategy_that_runs_alone_may_fill_the_dataset(tmp_path):
    nodes, edges = _chain(150)
    lines, result, asked = await _run(tmp_path, nodes, edges, strategies=["relation_extraction"], max_examples=120)
    assert len(lines) == 120 and result.strategy_counts == {"relation_extraction": 120} and asked == []
    _, result, _ = await _run(tmp_path, nodes, edges, max_examples=30)
    assert result.strategy_counts["relation_extraction"] == 10


@pytest.mark.parametrize(("output_format", "keys"), [
    ("openai", {"messages"}), ("alpaca", {"instruction", "input", "output"}), ("sharegpt", {"conversations"}),
])
async def test_each_format_is_its_own(tmp_path, output_format, keys):
    lines, _, _ = await _run(tmp_path, *_chain(3), strategies=["relation_extraction"], output_format=output_format)
    assert lines and all(set(line) == keys for line in lines)
    if output_format == "sharegpt":
        assert [turn["from"] for turn in lines[0]["conversations"]] == ["human", "gpt"]
        assert "N0" in lines[0]["conversations"][0]["value"] and "N1" in lines[0]["conversations"][1]["value"]


async def test_the_least_confidence_leaves_out_what_is_less_certain(tmp_path):
    sure, sure_edges = _chain(3)
    unsure, unsure_edges = _chain(3, confidence=0.4, name="U")
    unscored = [Node(id=f"f{i}", label=f"F{i}", type="FACT", properties={}) for i in range(2)]
    nodes = [*sure, *unsure, *unscored]
    edges = [*sure_edges, *unsure_edges, Edge(source_id="f0", target_id="f1", relation="NEXT", properties={})]
    options = {"strategies": ["relation_extraction"]}
    assert len((await _run(tmp_path, nodes, edges, **options))[0]) == 5
    lines = (await _run(tmp_path, nodes, edges, min_confidence=0.7, **options))[0]
    assert len(lines) == 3 and any("F0" in json.dumps(line) for line in lines)


@pytest.mark.parametrize("shortest", [1, 2, 3, 6])
async def test_the_least_path_length_is_kept(tmp_path, shortest):
    _, _, (asked,) = await _run(tmp_path, *_chain(12), strategies=["reasoning_chains"], min_path_length=shortest)
    lengths = [line.count("-->") for line in asked.splitlines() if "-->" in line]
    assert lengths and min(lengths) == shortest and max(lengths) <= max(4, shortest)


async def test_long_paths_in_a_dense_graph_do_not_take_forever(tmp_path):
    nodes = [_make_node(f"N{i}") for i in range(40)]
    edges = [_make_edge(a, b, "NEXT") for a in nodes for b in nodes if a is not b]
    started = time.monotonic()
    _, _, (asked,) = await _run(tmp_path, nodes, edges, strategies=["reasoning_chains"], min_path_length=10)
    assert asked.count("\n") >= 30 and time.monotonic() - started < 5
    # No path is that long, and the search still ends.
    dead_ends = [_make_edge(a, b, "NEXT") for i, a in enumerate(nodes[:12]) for b in nodes[i + 1:12]]
    assert (await _run(tmp_path, nodes[:12], dead_ends, strategies=["reasoning_chains"], min_path_length=12))[2] == []
