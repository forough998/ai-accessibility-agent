""" This file defines the rule groups for the evaluation process. 
 Each rule group contains a set of agent rules that are evaluated together.
 The structure of each rule group includes a unique identifier, 
 a human-readable name, and a list of issue codes that are associated with the rules in that group."""

RULE_GROUPS = {

    "alt": {
        "agent_rules": {
            "rule_code": "1.1.1",
            "rule_name": "WCAG 1.1.1 Non-text Content"
        }
    },

    "use_of_color": {
        "agent_rules": {
            "rule_code": "1.4.1",
            "rule_name": "WCAG 1.4.1 Use of Color"
        }
    },

    "keyboard_access": {
        "agent_rules": {
            "rule_code": "2.1.1",
            "rule_name": "WCAG 2.1.1 Keyboard"
        }
    },

    "keyboard_trap": {
        "agent_rules": {
            "rule_code": "2.1.2",
            "rule_name": "WCAG 2.1.2 No Keyboard Trap"
        }
    },

    "focus_order": {
        "agent_rules": {
            "rule_code": "2.4.3",
            "rule_name": "WCAG 2.4.3 Focus Order"
        }
    },

    "focus_visible": {
        "agent_rules": {
            "rule_code": "2.4.7",
            "rule_name": "WCAG 2.4.7 Focus Visible"
        }
    },

    "on_focus": {
        "agent_rules": {
            "rule_code": "3.2.1",
            "rule_name": "WCAG 3.2.1 On Focus"
        }
    },

    "on_input": {
        "agent_rules": {
            "rule_code": "3.2.2",
            "rule_name": "WCAG 3.2.2 On Input"
        }
    },

    "language_of_parts": {
        "agent_rules": {
            "rule_code": "3.1.2",
            "rule_name": "WCAG 3.1.2 Language of Parts"
        }
    },
}
