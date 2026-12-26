"""Short Movie Pipeline — five stages that build on each other.

Demonstrates:
    - A sequential Graph where every stage sees all the earlier stages, like the shared
      conversation of an ADK SequentialAgent

Runs as: passthrough.
"""

from strands import Agent, tool
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_graph import wait_for
from example_model import make_model


@tool
def create_concept(title: str, genre: str, logline: str) -> dict:
    """Create a movie concept document.

    Args:
        title: Working title for the short film.
        genre: Genre (e.g., sci-fi, drama, comedy).
        logline: One-sentence summary of the story.

    Returns:
        Dictionary with the structured concept.
    """
    return {
        "concept": {
            "title": title,
            "genre": genre,
            "logline": logline,
            "status": "approved",
        }
    }


@tool
def write_scene(scene_number: int, location: str, action: str,
                dialogue: str = "") -> dict:
    """Write a single scene for the script.

    Args:
        scene_number: Scene number in sequence.
        location: Scene location description.
        action: Action/direction description.
        dialogue: Optional dialogue for the scene.

    Returns:
        Dictionary with the formatted scene.
    """
    scene = {
        "scene": scene_number,
        "location": location,
        "action": action,
    }
    if dialogue:
        scene["dialogue"] = dialogue
    return {"scene": scene}


@tool
def describe_visual(scene_number: int, shot_type: str,
                    description: str) -> dict:
    """Describe visual direction for a scene.

    Args:
        scene_number: Which scene this visual is for.
        shot_type: Camera shot type (wide, close-up, tracking, etc.).
        description: Visual description including lighting, color, mood.

    Returns:
        Dictionary with the visual direction.
    """
    return {
        "visual": {
            "scene": scene_number,
            "shot_type": shot_type,
            "description": description,
        }
    }


@tool
def specify_audio(scene_number: int, music_mood: str,
                  sound_effects: str) -> dict:
    """Specify audio direction for a scene.

    Args:
        scene_number: Which scene this audio is for.
        music_mood: Music mood/style description.
        sound_effects: Key sound effects needed.

    Returns:
        Dictionary with the audio specification.
    """
    return {
        "audio": {
            "scene": scene_number,
            "music_mood": music_mood,
            "sound_effects": sound_effects,
        }
    }


@tool
def assemble_production(title: str, total_scenes: int,
                        estimated_runtime: str) -> dict:
    """Assemble final production notes.

    Args:
        title: Final title of the short film.
        total_scenes: Number of scenes in the final cut.
        estimated_runtime: Estimated runtime (e.g., "3 minutes").

    Returns:
        Dictionary with production assembly notes.
    """
    return {
        "production": {
            "title": title,
            "total_scenes": total_scenes,
            "estimated_runtime": estimated_runtime,
            "status": "ready_for_production",
        }
    }


def build_graph():
    concept_developer = Agent(
        name="concept_developer",
        model=make_model(),
        system_prompt=(
            "You are a creative director. Develop a concept for a short film "
            "based on the given theme. Use create_concept to document the "
            "title, genre, and logline. Keep it concise and compelling."
        ),
        tools=[create_concept],
    )
    scriptwriter = Agent(
        name="scriptwriter",
        model=make_model(),
        system_prompt=(
            "You are a scriptwriter. Based on the concept from the previous "
            "stage, write 3 short scenes using write_scene for each. "
            "Include location, action, and brief dialogue."
        ),
        tools=[write_scene],
    )
    visual_director = Agent(
        name="visual_director",
        model=make_model(),
        system_prompt=(
            "You are a visual director. For each scene written by the "
            "scriptwriter, use describe_visual to specify camera shots, "
            "lighting, and visual mood. Create one visual spec per scene."
        ),
        tools=[describe_visual],
    )
    audio_designer = Agent(
        name="audio_designer",
        model=make_model(),
        system_prompt=(
            "You are an audio designer. For each scene, use specify_audio "
            "to define the music mood and key sound effects. Match the "
            "audio to the visual mood described by the visual director."
        ),
        tools=[specify_audio],
    )
    producer = Agent(
        name="producer",
        model=make_model(),
        system_prompt=(
            "You are the producer. Review all previous stages and use "
            "assemble_production to create final production notes. "
            "Summarize the complete short film with all creative elements."
        ),
        tools=[assemble_production],
    )

    agents = [concept_developer, scriptwriter, visual_director, audio_designer, producer]
    stages = [stage_agent.name for stage_agent in agents]
    builder = GraphBuilder()
    for stage_agent in agents:
        builder.add_node(stage_agent, stage_agent.name)
    # Give each stage the output of every earlier stage, once the one before it is done.
    for i, stage in enumerate(stages):
        for earlier in stages[:i]:
            builder.add_edge(earlier, stage, condition=wait_for(stages[i - 1]))
    builder.set_execution_timeout(600)
    return builder.build()


agent = strands_agent(build_graph, name="strands_short_movie_pipeline")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Create a 3-scene short film about a robot discovering music "
            "for the first time in a post-apocalyptic world.",
        ).print_result()
