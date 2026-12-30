FEATURE_DIMENSION=2048

FEATURE_PIPELINE_VERSION="resnet50-imagenet-normalize-12-v1"

DEFECT_LABELS=(
    "dent",
    "glass_or_light_break",
    "normal",
    "scratch",
    "sever_crash",
    "tire_defect"
)

VISUAL_DISPATCH = {
    "dent": {
        "category_name": "bodywork_issue",
        "required_skill": "bodywork_technician",
        "priority": "MEDIUM",
    },
    "glass_or_light_break": {
        "category_name": "glass_or_light_issue",
        "required_skill": "auto_glazier",
        "priority": "HIGH",
    },
    "normal": {
        "category_name": "general_diagnostic",
        "required_skill": "general_technician",
        "priority": "LOW",
    },
    "scratch": {
        "category_name": "bodywork_issue",
        "required_skill": "bodywork_technician",
        "priority": "LOW",
    },
    "sever_crash": {
        "category_name": "collision_issue",
        "required_skill": "collision_repair",
        "priority": "CRITICAL",
    },
    "tire_defect": {
        "category_name": "tire_issue",
        "required_skill": "tire_specialist",
        "priority": "HIGH",
    },
}