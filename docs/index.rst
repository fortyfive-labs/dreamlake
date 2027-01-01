DreamLake
=========

Python SDK for ML experiment tracking and data storage. For the ``dl`` command
line run ``curl -fsSL https://dl.dreamlake.ai/install.sh | bash``. To log in, see
:doc:`authentication`.

**Version:** |RELEASE|

.. code-block:: bash

   pip install dreamlake

.. code-block:: python

   from dreamlake import Episode

   with Episode(prefix="robotics/data-collection", root=".dreamlake") as ep:
       ep.log("Recording started")
       ep.params.set(robot="UR5", frequency=100)
       ep.track("robot/joint_pos").append(q=[0.1, 0.2, 0.3], _ts=1.0)

.. toctree::
   :maxdepth: 2
   :caption: Guide
   :hidden:

   quickstart
   logging
   parameters
   tracks
   native-experiments
   experiment-workflow
   workflow
   dash-writer
   files
   cli
   api-client
   api/modules
   projects
   api/projects
   api/sources
   api/ownership
   robot-annotations
   reconstruction-schema
   dreamlake-db
   authentication
   sessions
   sandboxes
   tmux
   viewer
   hosts
   connections
   memos
   links
   asset-search
   bundle-visibility
   notes-diffs
   note-archive
   release-notes
   runs
   providers
   cicd
   api/runnables
   api/artifacts
   api/annotations
   infrastructure
   vault-import
   vault-passwords
   vault-key-rotation
   vault-kms
   vault-operations
   vault-write-recovery

.. toctree::
   :maxdepth: 2
   :caption: Examples
   :hidden:

   basic-training
   hyperparameter-search
   model-comparison

.. toctree::
   :maxdepth: 2
   :caption: Development
   :hidden:

   testing
   deployment
