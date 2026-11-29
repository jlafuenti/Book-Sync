"""Test stand-in for the parts of the Music Assistant server the Tandem provider uses.

Music Assistant is not published on PyPI, so the glue tests run against this stub.
Each class keeps only the attributes and methods ``tandem/provider.py`` and
``tandem/setup_flow.py`` touch, with the signatures and behaviour of Music Assistant's
``stable`` branch (music_assistant/models/provider.py, models/music_provider.py and
models/setup_flow.py). It is not a substitute for running the provider in a real
Music Assistant; see the README's "What is and is not tested".
"""
