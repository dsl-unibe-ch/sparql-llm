"""Validate output of a LLM, e.g. SPARQL queries generated."""

import functools
import json
from typing import Any

import anyio.to_thread
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig

from sparql_llm.agent.prompts import FIX_QUERY_PROMPT
from sparql_llm.agent.request_project import project_of
from sparql_llm.agent.state import State, StepOutput
from sparql_llm.config import Configuration
from sparql_llm.indexing.index_resources import endpoints_metadata
from sparql_llm.mcp_server import EMPTY_RESULT_PROMPT
from sparql_llm.project import allowed_endpoint, post_for
from sparql_llm.utils import QUERY_DEADLINE, QUERY_MAX_BYTES, logger, query_sparql, strip_think_blocks
from sparql_llm.validate_sparql import validate_sparql_in_msg


async def validate_output(state: State, config: RunnableConfig) -> dict[str, Any]:
    """LangGraph node to validate the output of a LLM call, e.g. SPARQL queries generated.

    Args:
        state (State): The current state of the conversation.
        config (RunnableConfig): Configuration for the model run.

    Returns:
        dict: A dictionary containing the model's response message.
    """
    configuration = Configuration.from_runnable_config(config)
    if not configuration.enable_output_validation:
        return {}
    # The model already has its query's results: this message is its answer, not a query to run.
    if state.results_delivered:
        return {"passed_validation": True}
    last_msg = strip_think_blocks(str(state.messages[-1].content))
    validation_target = getattr(state, "latest_model_output", last_msg) if configuration.natural_language_only else last_msg

    project = project_of(configuration)

    validation_steps: list[StepOutput] = []
    recall_messages: list[HumanMessage] = []
    # Checked against the selected dataset's endpoint, the only one the query can run on:
    # a comment naming another endpoint must not skip this dataset's schema check.
    validation_outputs = validate_sparql_in_msg(
        validation_target,
        endpoints_metadata.prefixes_for(project),
        endpoints_metadata.schema_for(project),
        endpoint_url=project.endpoint_url,
    )
    for validation_output in validation_outputs:
        if validation_output["fixed_query"]:
            logger.debug("Auto-fixed prefixes in generated SPARQL query")
            # Pass the fixed msg to the client (silent — no user-visible step)
            validation_steps.append(
                StepOutput(
                    type="fix-message",
                    label="",
                    details="",
                    fixed_message=last_msg.replace(
                        validation_output["original_query"],
                        validation_output["fixed_query"],
                    ),
                )
            )
            # If the only issue was missing prefixes (now fixed), skip the recall
            if not validation_output["errors"]:
                continue
        if validation_output["errors"]:
            # Recall the LLM to try to fix errors
            error_str = "- " + "\n- ".join(validation_output["errors"])
            validation_msg = f"The query generated in the original response is not valid according to the endpoints schema.\n### Validation results\n{error_str}\n### Erroneous SPARQL query\n```sparql\n{validation_output['original_query']}\n```\n### Original response\n{last_msg}\n"
            logger.info(f"SPARQL validation errors, retrying: {error_str}")
            validation_steps.append(
                StepOutput(
                    type="recall",
                    label="🔄 Refining query…",
                    details=validation_msg,
                )
            )
            # Add a new message to ask the model to fix the error
            recall_messages.append(
                HumanMessage(
                    content=f"Fix the SPARQL query helping yourself with the error message and context from previous messages in a way that it is a fully valid query.\n\nSPARQL query: {validation_output['original_query']}\n\nError messages:\n{error_str}",
                    # name="recall",
                    # additional_kwargs={"validation_results": error_str},
                )
            )

    response = {
        "steps": validation_steps,
        "messages": recall_messages,
        "try_count": state.try_count + 1 if recall_messages else state.try_count,
        "passed_validation": not recall_messages,
    }
    extracted = {}
    # Add structured output if a valid query was generated
    if validation_outputs and not recall_messages:
        if validation_outputs[-1].get("fixed_query"):
            extracted["sparql_query"] = validation_outputs[-1]["fixed_query"]
        else:
            extracted["sparql_query"] = validation_outputs[-1]["original_query"]
        # Queries only ever run on the selected dataset's endpoint (F2), whatever URL the
        # model wrote, another dataset's included.
        endpoint_url, endpoint_note = allowed_endpoint(validation_outputs[-1]["endpoint_url"], project)
        extracted["sparql_endpoint_url"] = endpoint_url
        # The editor link sends the query the way the dataset's endpoint takes it.
        extracted["sparql_request_method"] = project.method
        response["structured_output"] = extracted

        # Automatically execute the SPARQL query
        if configuration.enable_sparql_execution and not configuration.use_tools:
            sparql_query = extracted.get("sparql_query")
            endpoint_url = extracted.get("sparql_endpoint_url")
            if sparql_query and endpoint_url:
                execute_resp = ""
                # Results the model answers from end the loop and use no repair; failures do.
                delivered = False
                try:
                    # In a thread: the one worker's event loop keeps serving others while the endpoint answers.
                    res = await anyio.to_thread.run_sync(
                        functools.partial(
                            query_sparql,
                            sparql_query,
                            endpoint_url,
                            timeout=10,
                            check_service_desc=False,
                            post=post_for(project),
                            max_bytes=QUERY_MAX_BYTES,
                            deadline=QUERY_DEADLINE,
                        )
                    )
                    res_bindings = res.get("results", {}).get("bindings", [])
                    if len(res_bindings) == 0 and state.try_count >= configuration.max_try_fix_sparql:
                        # No repair left: "nothing found" is then the answer, not a reason to give up.
                        execute_resp = f"Query on {endpoint_url} returned no results, and there are no attempts left to change it. Tell the user that nothing was found for this question. Do NOT generate another SPARQL query.\n```sparql\n{sparql_query}\n```"
                        delivered = True
                    elif len(res_bindings) == 0:
                        # Empty can be the real answer ("no children recorded"): do not push the model to loosen a correct query.
                        execute_resp = f"Query on {endpoint_url}: {EMPTY_RESULT_PROMPT}\n```sparql\n{sparql_query}\n```"
                    elif res_bindings and len(res_bindings) > 50:
                        # Truncate the results if too large
                        execute_resp = f"Executed query on {endpoint_url}:\n```sparql\n{sparql_query}\n```\n\nResults (showing first 50 out of {len(res_bindings)} results):\n```\n{json.dumps(res_bindings[:200], indent=2)}\n```\n\nNow write the final answer to the user using ONLY these results. Do NOT generate another SPARQL query."
                        delivered = True
                    else:
                        execute_resp = f"Executed query on {endpoint_url}:\n```sparql\n{sparql_query}\n```\n\nResults:\n```\n{json.dumps(res, indent=2)}\n```\n\nNow write the final answer to the user using ONLY these results. Do NOT generate another SPARQL query."
                        delivered = True
                except Exception as e:
                    execute_resp = f"Query on {endpoint_url} returned error:\n\n{e}\n\n{FIX_QUERY_PROMPT}\n```sparql\n{sparql_query}\n```"
                # print("EXECUTE RESP", execute_resp)
                recall_messages.append(
                    # FunctionMessage(
                    HumanMessage(
                        content=execute_resp,
                        name="execute_sparql_query",
                    )
                )
                response["messages"] = recall_messages
                response["passed_validation"] = False
                response["results_delivered"] = delivered
                response["try_count"] = state.try_count if delivered else state.try_count + 1
                validation_steps.append(
                    StepOutput(
                        type="recall",
                        label="⚡️ SPARQL query executed, see raw results",
                        details=f"{endpoint_note}\n\n{execute_resp}" if endpoint_note else execute_resp,
                    )
                )
                response["steps"] = validation_steps
    return response
