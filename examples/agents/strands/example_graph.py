"""Edge condition shared by the Strands graph examples."""


def wait_for(*node_ids):
    """An edge condition that holds once every node in ``node_ids`` has completed.

    A Strands graph node starts as soon as any one of its incoming edges is satisfied. A
    node with several inputs needs this condition on its edges to wait for all of them.
    """

    def all_completed(state) -> bool:
        return set(node_ids) <= {node.node_id for node in state.completed_nodes}

    return all_completed
