# Benchmarks

How good answers with SpAIder are, what they cost, and how that was measured, including what was not measured and where SpAIder is no better than others.

> **Re-measured on 0.5.0 (November 2026), private corpus only:** 16 questions, 4 sweeps per arm, independent `gpt-4o` judge. GEval went from 0.00 to 0.96 (95% CI 0.89 to 1.00), F1 to 0.78 and Exact Match to 0.69, all within the intervals published below. See the [full scorecard](../benchmarks/reports/scorecard_acmeai_0.5.md). The public HotpotQA figures, the cost figures and the head-to-head comparison below were measured on earlier versions and have not been rerun.


Benchmarked on **24 HotpotQA** multi-hop questions + a **16-question private corpus**, scored on EM / F1 / GEval (LLM-judge), **8 sweeps**, **95% CIs cluster-bootstrapped over the distinct questions** (not the graded rows), with an **independent gpt-4o judge**.

### Accuracy: the value is the memory, not the model

| Metric | HotpotQA (*public, the LLM memorized it*) | AcmeAI (*private, the LLM can't know it*) |
|--------|---|---|
| **GEval** (gpt-4o judge) | 0.43 → 0.77 (**+0.34**) ✅ | **0.00 → 0.97 (+0.97)** ✅ |
| F1 | 0.09 → 0.70 (**+0.61**) ✅ | 0.00 → 0.78 (**+0.78**) ✅ |
| Exact Match | 0.00 → 0.52 (**+0.52**) ✅ | 0.00 → 0.72 (**+0.72**) ✅ |

*vanilla (gpt-4o-mini alone) → with-SpAIder. ✅ = lift's 95% CI excludes 0.*

<sub>Re-validated against the current code (2026-06): across 6 fresh sweeps, F1 and Exact-Match reproduce within their 95% CIs, GEval reproduces for HotpotQA (0.72 [0.65, 0.79]), and AcmeAI GEval is corroborated by its 0.70 exact-match rate (a hard floor for GEval).</sub>

On **private data the LLM has never seen**, the bare LLM scores **0.00 on every metric** and SpAIder lifts semantic correctness to **0.97**. That is the entire value of the memory. Even on public trivia the LLM already half-knows, grounding the answer in retrieved facts still lifts it markedly (0.43 → 0.77).

<sub>**Head-to-head:** on identical corpora, questions and an independent gpt-4o judge, SpAIder is **statistically tied with Mem0 and Cognee** , every system-vs-system difference falls within its 95% CI , while all three beat a bare model by a wide margin on private data. Full reproducible table (3 corpora, both retrieval-isolated and native modes): [benchmarks/reports/COMPARISON_SYSTEMS.md](../benchmarks/reports/COMPARISON_SYSTEMS.md).</sub>

### Cost: flat as your knowledge base grows

Getting from **0.00 to 0.97** means grounding the answer in your data. The brute-force way, pasting your entire knowledge base into every prompt (*context-stuffing*), reaches the same accuracy, but its cost grows with every fact you add and eventually hits a hard wall. SpAIder retrieves only the relevant slice, so it **matches that accuracy at a flat, corpus-independent cost**.

<p align="center">
  <img src="images/token-scaling.png" alt="Cost per query vs private knowledge-base size: SpAIder stays flat while context-stuffing climbs into the GPT-4o token limit" width="88%">
  <br>
  <sub><i>Your data can be a library. SpAIder reads only the chapter that matters, and answers like it read everything.</i></sub>
</p>

- **SpAIder:** ~flat **$0.002 / query** at any corpus size (it sends a bounded retrieved slice, not the whole corpus).
- **Context-stuffing:** cost climbs linearly, **crosses SpAIder at ~15k tokens** (roughly a 30-page document), and above **~30k tokens** the request is rejected outright by the model's token limits. SpAIder is unaffected.

So on a private knowledge base of any real size, SpAIder is both **more accurate than the model alone** (0.97 vs 0.00) **and cheaper than stuffing the corpus**, and it keeps working where context-stuffing cannot.

→ Full results: **[benchmarks/reports/COMPARISON.md](../benchmarks/reports/COMPARISON.md)** · per-corpus [HotpotQA](../benchmarks/reports/scorecard_hotpotqa.md) / [AcmeAI](../benchmarks/reports/scorecard_acmeai.md) · token economics + methodology: **[docs/token-economics.md](token-economics.md)** · reproduce with `make bench-scorecard`.

### Does the memory help a coding agent? Yes, but no more than a file

December 2026, SpAIder 0.10. Our first test (below) was too easy to show anything, so we made a harder one, with a project that is not ours: [Datasette](https://github.com/simonw/datasette). Its maintainer writes decisions into the issues before building them. A script split their issue comments since 2024 into single statements and left out very short pieces, code and links. That gave about 2,700 notes, and nobody chose or rewrote one by hand. Then we gave the same agent (Claude Sonnet 5.6 in Claude Code) 11 tasks that each depend on one of these decisions. The task never says that there is a decision.

We tried 21 tasks with the code alone and kept only those that failed 3 times of 3: 15 at first, which left 7, then six more by the same rule. The rules, the tasks and the hidden checks were fixed before the first of the 99 runs that count. A task counts as solved if at least 2 of 3 runs pass.

| What the agent has | Tasks solved | Runs passed | Found the decision |
|---|---|---|---|
| Only the code | 0 of 11 | 0 of 33 | |
| The code and 2,700 notes in one file | 11 of 11 | 30 of 33 | 33 of 33 |
| The code and the same notes in SpAIder | 10 of 11 | 27 of 33 | 30 of 33 |

- **Against a plain file: SpAIder does not help.** It solved one task less. Our rule asked for three more. The file was too long to read as a whole, but the agent searched it by word and by issue number, and found the decision every time.
- **Against only the code: it helps,** in 10 tasks of 11. The zero in the first row is there because we chose the tasks that way. "Solved" means done the way the maintainer had decided. In 6 of the 11 tasks that includes an exact name, which no agent can guess, so some of the failed runs had built something that works.
- **Why SpAIder missed three:** twice its search did not return a note that was there and that fitted the question. Once it returned a note, but not the one right after it: "I think I'll make it POST only". On its own, that does not say what "it" is. In the file, a search for the issue number shows the whole thread. Each time SpAIder also said that the rest "was never stored", which was wrong.
- **When the decision was found,** both did the same: 30 of 33 runs passed with the file, 27 of 30 with SpAIder.
- **Time and tokens:** SpAIder cost the most. The median run read 491,000 tokens with only the code, 652,000 with the file and 723,000 with SpAIder. It took 5.9, 5.4 and 5.7 minutes, on average 6.5, 5.8 and 7.3. Filling SpAIder cost about 1.10 USD for the model and took 35 minutes. The file cost nothing.
- **One check was too strict:** it refused two right solutions, one with the file and one with SpAIder. We found that after counting. Corrected, it is 31 and 28 runs, the same tasks, and the same verdict.

**Not tested:** several agents or people with one memory, notes that a person has reviewed, other models, and other projects. Three of the 11 decisions replaced an earlier one, too few to say anything about outdated notes on their own. Five of the 2,722 notes could not be loaded into SpAIder, none of them needed for a task.

### The first test: too easy to show anything

December 2026, SpAIder 0.9. We gave the same agent (Claude Sonnet 5.6 in Claude Code) 12 small tasks from our own history, each in three ways and three times: 108 runs. The rules were written down before the first run that counts. A pilot of 9 runs came first. After it we changed two checks and the search of SpAIder, which may have helped in the one task that SpAIder won. A task counts as solved if at least 2 of 3 runs pass a check that the agent cannot see.

| What the agent has | Tasks solved | Runs passed | With our wrong checks corrected |
|---|---|---|---|
| Only the code | 10 of 12 | 31 of 36 | 11 of 12, 34 of 36 |
| The code and 63 notes in one file | 12 of 12 | 34 of 36 | 12 of 12, 36 of 36 |
| The code and the same notes in SpAIder | 11 of 12 | 33 of 36 | 12 of 12, 35 of 36 |

- **Against only the code:** SpAIder solved one task more and lost none. Our rule asked for six more, so this does not show that it helps.
- **Against a plain file:** no better. With 63 notes, a file that the agent reads as a whole does the same job.
- **Time and tokens:** no clear difference either. The median run took 1.1 minutes with only the code, 0.9 with the file and 1.2 with SpAIder.
- **Why so little:** the agent solved nearly everything from the code alone. Only one task really needed a note: how small models write their sources. Without notes 1 of 3 runs got it right, with the file 3, with SpAIder 2. In the third, the search did not find the note.
- **Our wrong checks:** two checks refused a right fix that was made in another way than ours, in seven runs. We found that after counting, so both numbers are here. The verdict is the same.

**Not tested:** more notes than fit into one file, several agents or people with one memory, notes that are outdated or contradict each other, and other projects than our own. We chose the tasks and wrote the notes ourselves.

### Continual learning: does it forget?

Memory systems are sold on ingest and recall, but nobody reports what happens to *earlier* knowledge as *new* knowledge arrives. SpAIder ships a reproducible **continual-learning benchmark** that measures exactly that: ingest a task, then re-probe earlier tasks to quantify **forgetting** (accuracy lost on old knowledge) and **knowledge transfer** (whether earlier learning helps later tasks). To our knowledge, no other memory system publishes this.

On the example sequences (invented private corpora the model cannot know), SpAIder retains **~89% of earlier-task accuracy** after learning new tasks, with **near-zero average forgetting**, and occasionally *positive* backward transfer (later learning reinforcing an earlier fact).

- Run one: `python -m benchmarks.continual.sequence_runner --sequence benchmarks/continual/sequences/example_org_products.yaml`
- A/B the synaptic engine against classic retrieval, per agent: `--memory-mode on|off`
- Results render in the dashboard's **Continual learning** tab (accuracy matrix + forgetting/transfer).

<sub>This is a measurement tool, not a leaderboard claim: on the current sequences the synaptic engine and classic retrieval score within noise of each other. The benchmark exists so that as the cognitive layer evolves, any real gain is provable rather than asserted.</sub>
