"""
METADATA SYNC MANIFEST
======================
This file is the single source of truth for all coded values in your database
and their human-readable meanings. It is used by sync_metadata.py to build
the Qdrant hybrid vector collection that powers Track B semantic search.

HOW TO USE:
  - Add every table that contains coded or enumerated column values.
  - For each column, provide a plain English context_label describing what it stores.
  - For columns that use short codes (e.g. 'Y'/'N', department codes, earning codes),
    populate the glossary with every code and its meaning.
  - For columns that store free text or numeric values with no fixed codes,
    leave the glossary as an empty dict {}.

WHY THIS MATTERS:
  The richer and more accurate this manifest is, the better the system will
  resolve natural language queries into correct SQL WHERE clause literals.
  For example, without this manifest the system cannot know that
  "Paint Shop" maps to department code '1111' in your database.

FORMAT:
  METADATA_SYNC_MANIFEST = {
      "TABLE_NAME": {
          "COLUMN_NAME": {
              "context_label": "Plain English description of this column",
              "glossary": {
                  "CODE": "What this code means in plain English",
              }
          },
      }
  }

INSTRUCTIONS FOR YOUR OWN DEPLOYMENT:
  Replace the dummy tables and values below with your actual database tables,
  column names, and the real codes stored in your system. The more complete
  this file is, the more accurate the Text2SQL results will be.
  After editing this file, re-run sync_metadata.py to rebuild the Qdrant collection.
"""

METADATA_SYNC_MANIFEST = {

    # ------------------------------------------------------------------
    # EXAMPLE TABLE 1: Department or organisational unit master
    # Replace with your actual department/organisation table name
    # ------------------------------------------------------------------
    "DEPARTMENT_MASTER": {
        "DEPARTMENT_CODE": {
            "context_label": "Internal department identification code",
            "glossary": {
                "D001": "EXAMPLE DEPARTMENT A",
                "D002": "EXAMPLE DEPARTMENT B",
                "D003": "EXAMPLE DEPARTMENT C",
                # Add all your real department codes here
            }
        },
        "DEPARTMENT_TYPE": {
            "context_label": "High-level category classifying the department function",
            "glossary": {
                "P": "PRODUCTION",
                "M": "MAINTENANCE",
                "C": "COMMERCIAL",
                # Add or modify types to match your organisation
            }
        },
        "DEPARTMENT_STATUS": {
            "context_label": "Whether the department is currently active or inactive",
            "glossary": {
                "Y": "ACTIVE",
                "N": "INACTIVE"
            }
        },
        "DEPARTMENT_NAME": {
            "context_label": "Full descriptive name of the department",
            "glossary": {}  # Free text column — no codes to map
        }
    },

    # ------------------------------------------------------------------
    # EXAMPLE TABLE 2: Earnings or salary component master
    # Replace with your actual earnings/payroll component table name
    # ------------------------------------------------------------------
    "EARNINGS_MASTER": {
        "EARNING_CODE": {
            "context_label": "Payroll earning component and allowance codes",
            "glossary": {
                "E01": "EXAMPLE BASIC PAY",
                "E02": "EXAMPLE HOUSE RENT ALLOWANCE",
                "E03": "EXAMPLE TRANSPORT ALLOWANCE",
                "E04": "EXAMPLE SPECIAL ALLOWANCE",
                "E05": "EXAMPLE OVERTIME PAY",
                # Add all your real earning codes here
            }
        },
        "EARNING_TYPE": {
            "context_label": "Whether the earning component is fixed or variable",
            "glossary": {
                "F": "FIXED",
                "V": "VARIABLE"
            }
        },
        "EARNING_STATUS": {
            "context_label": "Whether this earning component is currently in use",
            "glossary": {
                "A": "ACTIVE",
                "I": "INACTIVE"
            }
        }
    },

    # ------------------------------------------------------------------
    # EXAMPLE TABLE 3: Deduction component master
    # Replace with your actual deductions table name
    # ------------------------------------------------------------------
    "DEDUCTIONS_MASTER": {
        "DEDUCTION_CODE": {
            "context_label": "Payroll deduction component codes",
            "glossary": {
                "D01": "EXAMPLE PROVIDENT FUND",
                "D02": "EXAMPLE PROFESSIONAL TAX",
                "D03": "EXAMPLE INCOME TAX",
                "D04": "EXAMPLE LOAN RECOVERY",
                # Add all your real deduction codes here
            }
        },
        "DEDUCTION_TYPE": {
            "context_label": "Whether the deduction is statutory or voluntary",
            "glossary": {
                "S": "STATUTORY",
                "V": "VOLUNTARY"
            }
        }
    },

    # ------------------------------------------------------------------
    # EXAMPLE TABLE 4: Employee master
    # Replace with your actual employee table name
    # ------------------------------------------------------------------
    "EMPLOYEE_MASTER": {
        "EMPLOYMENT_STATUS": {
            "context_label": "Current employment status of the employee",
            "glossary": {
                "A": "ACTIVE",
                "R": "RESIGNED",
                "T": "TERMINATED",
                "S": "SUSPENDED"
            }
        },
        "EMPLOYEE_TYPE": {
            "context_label": "Category of employment contract",
            "glossary": {
                "P": "PERMANENT",
                "C": "CONTRACT",
                "T": "TRAINEE",
                "D": "DAILY WAGE"
            }
        },
        "MARITAL_STATUS": {
            "context_label": "Marital status of the employee",
            "glossary": {
                "S": "SINGLE",
                "M": "MARRIED",
                "D": "DIVORCED",
                "W": "WIDOWED"
            }
        },
        "GENDER": {
            "context_label": "Gender of the employee",
            "glossary": {
                "M": "MALE",
                "F": "FEMALE"
            }
        },
        "TRANSPORT_FLAG": {
            "context_label": "Whether the employee uses company-provided transport",
            "glossary": {
                "Y": "Yes",
                "N": "No"
            }
        },
        "EMPLOYEE_NAME": {
            "context_label": "Full name of the employee",
            "glossary": {}  # Free text — no codes
        },
        "DATE_OF_JOINING": {
            "context_label": "Date on which the employee joined the organisation",
            "glossary": {}  # Date column — no codes
        }
    },

    # ------------------------------------------------------------------
    # Add more tables below following the same pattern
    # ------------------------------------------------------------------

}
