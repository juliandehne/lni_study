
# Modifications: 1. Added "insufficient_information" to each category
#                2. The "(other ..."s have been commented out

Q = [
     ['1',
      '0'],

     ["datenerhebung",
      "datenanalyse",
      "simulation_modellierung",
      "human_facing_intervention",
      "visualisierung_dissemination",
      "formal_verification",
      "research_infrastructure_support",
      "proof_of_concept_product",
      "product_result",
      "insufficient_information"],

     ["projektdefinition",
      "anforderungen",
      "entwurf",
      "implementierung",
      "testen_qualitaetssicherung",
      "deployment_betrieb",
      "insufficient_information"],

    # The things commented out are NOT unique
    # Added "conceptual"
     ["script",
      "library_package",
      "full_stack_application",
      "numerical_mathematical",
      "analysis_pipeline",
      "embedded_hardware",
      "plugin_extension",
      "domain_specific_language",
      "vr_application",
      "middleware_service",
      "ml_model",
      "conceptual",
    # "conceptual  (other coder)",
    # "ml_model;numerical_mathematical  (other coder)",
      "insufficient_information"],

    # The things commented out are NOT unique
    # Added "php" and "conceptual"
     ["python",
      "java_jvm",
      "javascript_web",
      "c_cpp",
      "csharp_dotnet",
      "r_lang",
      "matlab",
      "sql_db",
      "perl",
      "ada",
      "xml_xsd",
      "hardware_description_languages",
      "flash_animation_tools",
      "visual_basic",
      "linden_scripting_language",
      "scratch_programming_environment",
      "alloy_language",
      "formal_specification_languages",
      "go",
      "hpc_parallel_computing",
      "php",
      "conceptual",
    # "c_cpp;hpc_parallel_computing  (other coder)",
    # "c_cpp;sql_db;hpc_parallel_computing  (other coder)",
    # "conceptual  (other coder)",
    # "go;sql_db  (other coder)",
    # "java_jvm;ada  (other coder)",
    # "java_jvm;xml_xsd;hpc_parallel_computing  (other coder)",
    # "php;csharp_dotnet  (other coder)",
    # "php;java_jvm;xml_xsd  (other coder)",
      "insufficient_information"],

    # The things commented out are NOT unique
     ["testing",
      "usability_study",
      "empirical_study",
      "conceptual_evaluation",
      "planned",
      "benchmarking",
      "performance_evaluation",
      "alternatives_comparison",
    # "benchmarking;performance_evaluation;alternatives_comparison  (other coder)",
    # "performance_evaluation  (other coder)",
      "insufficient_information"]
      ]

Kategorien = [
        "Contains research software?",
        "Zweck im Forschungsprozess",
        "Phase im Software-Lebenszyklus",
        "Art der Software",
        "Techstack / Programmiersprachen",
        "Evaluation der Forschungssoftware"
         ]
