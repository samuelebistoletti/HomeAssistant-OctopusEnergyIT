"""GraphQL documents sent to the Kraken API.

``tests/test_graphql_schema.py`` validates every one of them against the
schema in ``tests/fixtures``.
"""

# The full account query: account, properties, supply points and devices.
COMPREHENSIVE_QUERY = """
query ComprehensiveDataQuery($accountNumber: String!) {
  account(accountNumber: $accountNumber) {
    id
    ledgers {
      balanceDetails {
        amountAsMinorUnits
      }
      ledgerType
    }
    properties {
      id
      electricitySupplyPoints {
        id
        pod
        distributorPhoneNumber
        status
        enrolmentStatus
        enrolmentStartDate
        supplyStartDate
        cancellationReason
        isSmartMeter
        product {
          __typename
          ... on ElectricityProductType {
            code
            description
            displayName
            fullName
            termsAndConditionsUrl
            validTo
            params {
              productType
              annualStandingCharge
              consumptionCharge
              consumptionChargeF2
              consumptionChargeF3
            }
            prices {
              productType
              annualStandingCharge
              annualStandingChargeUnits
              consumptionCharge
              consumptionChargeF2
              consumptionChargeF3
              consumptionChargeUnits
            }
          }
        }
        agreements(first: 10) {
          edges {
            node {
              id
              validFrom
              validTo
              agreedAt
              terminatedAt
              isActive
              product {
                __typename
                ... on ElectricityProductType {
                  code
                  description
                  displayName
                  fullName
                  termsAndConditionsUrl
                  validTo
                  params {
                    productType
                    annualStandingCharge
                    consumptionCharge
                    consumptionChargeF2
                    consumptionChargeF3
                  }
                  prices {
                    productType
                    annualStandingCharge
                    annualStandingChargeUnits
                    consumptionCharge
                    consumptionChargeF2
                    consumptionChargeF3
                    consumptionChargeUnits
                  }
                }
              }
            }
          }
        }
      }
      gasSupplyPoints {
        id
        pdr
        status
        enrolmentStatus
        enrolmentStartDate
        supplyStartDate
        cancellationReason
        isSmartMeter
        product {
          __typename
          ... on GasProductType {
            code
            description
            displayName
            fullName
            termsAndConditionsUrl
            validTo
            params {
              productType
              annualStandingCharge
              consumptionCharge
            }
            prices {
              annualStandingCharge
              consumptionCharge
            }
          }
        }
        agreements(first: 10) {
          edges {
            node {
              id
              validFrom
              validTo
              agreedAt
              terminatedAt
              isActive
              product {
                __typename
                ... on GasProductType {
                  code
                  description
                  displayName
                  fullName
                  termsAndConditionsUrl
                  validTo
                  params {
                    productType
                    annualStandingCharge
                    consumptionCharge
                  }
                  prices {
                    annualStandingCharge
                    consumptionCharge
                  }
                }
              }
            }
          }
        }
      }
    }
  }
  devices(accountNumber: $accountNumber) {
    status {
      currentState
      isSuspended
    }
    preferences {
      mode
      schedules {
        dayOfWeek
        max
        min
        time
      }
      targetType
      unit
      gridExport
    }
    preferenceSetting {
      deviceType
      id
      mode
      scheduleSettings {
        id
        max
        min
        step
        timeFrom
        timeStep
        timeTo
      }
      unit
    }
    name
    integrationDeviceId
    id
    deviceType
    alerts {
      message
      publishedAt
    }
    capabilities {
      __typename
    }
    reAuthenticationState {
      isEligible
    }
    ... on SmartFlexVehicle {
      id
      name
      status {
        currentState
        isSuspended
      }
      make
      model
      vehicleBatterySize
      chargePointPowerOutput
    }
  }
}
"""

# Fast-cycle query: only the SmartFlex devices block of COMPREHENSIVE_QUERY.
DEVICES_QUERY = (
    "\nquery DevicesQuery($accountNumber: String!) {\n"
    + COMPREHENSIVE_QUERY[COMPREHENSIVE_QUERY.index("  devices(accountNumber") :]
)

# Query to get latest gas meter readings
GAS_METER_READINGS_QUERY = """
query GasMeterReadings(
  $accountNumber: String!
  $pdr: String!
  $dateFrom: Date
  $dateTo: Date
  $first: Int
  $last: Int
) {
  gasMeterReadings(
    accountNumber: $accountNumber
    pdr: $pdr
    dateFrom: $dateFrom
    dateTo: $dateTo
    first: $first
    last: $last
  ) {
    edges {
      node {
        readingDate
        readingType
        readingSource
        consumptionValue
      }
    }
  }
}
"""

# Query to get electricity measurements for a supply point
PROPERTY_ELECTRICITY_MEASUREMENTS_QUERY = """
query ElectricityMeasurements(
  $propertyId: ID!
  $pod: String!
  $startOn: Date
  $endOn: Date
  $first: Int
  $last: Int
) {
  property(id: $propertyId) {
    measurements(
      startOn: $startOn
      endOn: $endOn
      first: $first
      last: $last
      utilityFilters: [
        {
          electricityFilters: {
            marketSupplyPointId: $pod
            readingFrequencyType: POINT_IN_TIME
            readingDirection: CONSUMPTION
          }
        }
      ]
    ) {
      edges {
        node {
          value
          unit
          readAt
          source
          metaData {
            utilityFilters {
              ... on ElectricityFiltersOutput {
                registerId
                readingQuality
                marketSupplyPointId
              }
            }
          }
        }
      }
    }
  }
}
"""

# Daily electricity consumption split into the F1/F2/F3 time bands. Kraken
# Italy supports no finer interval (KT-CT-4710) and publishes a day about two
# days later. A page can hold the whole history; one year is read at a time.
ELECTRICITY_DAILY_QUERY = """
query ElectricityDaily(
  $propertyId: ID!
  $pod: String!
  $startOn: Date
  $first: Int
  $after: String
) {
  property(id: $propertyId) {
    measurements(
      startOn: $startOn
      first: $first
      after: $after
      utilityFilters: [
        {
          electricityFilters: {
            marketSupplyPointId: $pod
            readingFrequencyType: DAY_INTERVAL
            readingDirection: CONSUMPTION
          }
        }
      ]
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      edges {
        node {
          value
          ... on IntervalMeasurementType {
            startAt
            endAt
          }
          metaData {
            statistics {
              label
              value
            }
          }
        }
      }
    }
  }
}
"""

# Simple account discovery query
ACCOUNT_DISCOVERY_QUERY = """
query {
  viewer {
    accounts {
      number
    }
  }
}
"""

SET_DEVICE_PREFERENCES_MUTATION = """
mutation SetDevicePreferences($input: SmartFlexDevicePreferencesInput!) {
  setDevicePreferences(input: $input) {
    id
  }
}
"""

DEVICE_SUSPENSION_MUTATION = """
mutation UpdateDeviceSmartControl($input: SmartControlInput!) {
  updateDeviceSmartControl(input: $input) {
    id
  }
}
"""

FLEX_PLANNED_DISPATCHES_QUERY = """
query FlexPlannedDispatches($deviceId: String!) {
  flexPlannedDispatches(deviceId: $deviceId) {
    end
    energyAddedKwh
    start
    type
  }
}
"""

BOOST_CHARGE_MUTATION = """
mutation updateBoostCharge($input: UpdateBoostChargeInput!) {
  updateBoostCharge(input: $input) {
    id
  }
}
"""

LOGIN_MUTATION = """
mutation krakenTokenAuthentication($email: String!, $password: String!) {
  obtainKrakenToken(input: { email: $email, password: $password }) {
    token
    payload
    refreshToken
    refreshExpiresIn
  }
}
"""

REFRESH_TOKEN_MUTATION = """
mutation krakenTokenRefresh($refreshToken: String!) {
  obtainKrakenToken(input: { refreshToken: $refreshToken }) {
    token
    payload
    refreshToken
    refreshExpiresIn
  }
}
"""

CHARGING_SESSION_FIELDS = """
chargingSessions(last: $last, before: $before) {
  pageInfo {
    hasPreviousPage
  }
  edges {
    node {
      start
      end
      stateOfChargeChange
      stateOfChargeFinal
      energyAdded {
        value
        unit
      }
      cost {
        amountAsMinorUnits
        currencyDetails {
          iso4217CurrencyCode
        }
      }
      ... on SmartFlexChargingSession {
        type
      }
    }
  }
}
"""

CHARGING_SESSIONS_QUERY = f"""
query ChargingSessions(
  $accountNumber: String!, $deviceId: String!, $last: Int!, $before: DateTime
) {{
  devices(accountNumber: $accountNumber, deviceId: $deviceId) {{
    id
    ... on SmartFlexChargePoint {{
      {CHARGING_SESSION_FIELDS}
    }}
    ... on SmartFlexVehicle {{
      {CHARGING_SESSION_FIELDS}
    }}
  }}
}}
"""

SUBMIT_GAS_SELF_READING_MUTATION = """
mutation SubmitGasSelfReading($input: SubmitGasSelfReadingInput!) {
  submitGasSelfReading(input: $input) {
    submitted
  }
}
"""

RATE_LIMIT_INFO_QUERY = """
query RateLimitInfo {
  rateLimitInfo {
    pointsAllowanceRateLimit {
      limit
      remainingPoints
      usedPoints
      ttl
      isBlocked
    }
    fieldSpecificRateLimits(first: 50) {
      edges {
        node {
          field
          rate
          ttl
          isBlocked
        }
      }
    }
  }
}
"""

# Bills of an account, newest first. Italian bills are PeriodBasedDocumentType
# (one per supply and month); the other types are read for older accounts.
# ``openingBalance``/``closingBalance`` are left out on purpose: on some
# period-based documents they fail with KT-CT-7899, which nulls the whole bill.
BILL_TRANSACTION_FIELDS = """
__typename
postedDate
title
reasonCode
amounts { net tax gross }
... on BillCharge {
  consumption { startDate endDate quantity unit usageCost supplyCharge }
}
"""

BILLS_QUERY = f"""
query Bills($accountNumber: String!, $first: Int!, $after: String) {{
  account(accountNumber: $accountNumber) {{
    bills(
      first: $first
      after: $after
      orderBy: ISSUED_DATE_DESC
      includeBillsWithoutPDF: true
      includeHistoricStatements: true
      includeInvoices: true
    ) {{
      pageInfo {{ hasNextPage endCursor }}
      edges {{
        node {{
          __typename
          id
          billType
          fromDate
          toDate
          issuedDate
          attachments {{ edges {{ node {{ filename }} }} }}
          ... on PeriodBasedDocumentType {{
            identifier
            isAnnulled
            totalCharges {{ grossTotal taxTotal }}
            totalCredits {{ grossTotal }}
            documentDebtPosition {{ dueDate expectedAmount remainingAmount }}
            transactions(first: 50) {{
              edges {{ node {{ {BILL_TRANSACTION_FIELDS} }} }}
            }}
          }}
          ... on StatementType {{
            paymentDueDate
            totalCharges {{ grossTotal taxTotal }}
            totalCredits {{ grossTotal }}
          }}
          ... on InvoiceType {{
            invoiceIdentifier: identifier
            isAnnulled
            totalCharges {{ grossTotal taxTotal }}
            totalCredits {{ grossTotal }}
          }}
        }}
      }}
    }}
  }}
}}
"""

BILL_ATTACHMENTS_QUERY = """
query BillAttachments($accountNumber: String!, $billId: ID!, $billType: BillTypeEnum) {
  account(accountNumber: $accountNumber) {
    bill(id: $billId, billType: $billType) {
      id
      attachments {
        edges {
          node {
            filename
            temporaryUrl
            temporaryUrlExpiresAt
          }
        }
      }
    }
  }
}
"""
