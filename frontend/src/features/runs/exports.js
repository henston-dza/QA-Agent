/** Every file the server can produce for a finished run. */
export const EXPORTS = [
  { format: 'html', label: 'HTML report', file: 'html', icon: 'page', text: 'The complete report with pictures, for reading and archiving.' },
  { format: 'pdf', label: 'PDF report', file: 'pdf', icon: 'reports', text: 'The summary for sending or printing.' },
  { format: 'excel', label: 'Excel workbook', file: 'xlsx', icon: 'table', text: 'Findings as a table for sorting and tracking.' },
  { format: 'json', label: 'JSON data', file: 'json', icon: 'code', text: 'Everything the run recorded, for other programs.' },
  { format: 'junit', label: 'JUnit XML', file: 'xml', icon: 'check', text: 'Test results for a build server.' },
  { format: 'allure', label: 'Allure results', file: 'zip', icon: 'layers', text: 'Results for an Allure report.' },
  { format: 'csv', label: 'Findings (CSV)', file: 'csv', icon: 'bugs', text: 'One line for each finding.' },
  { format: 'test_cases_csv', label: 'Test cases (CSV)', file: 'csv', icon: 'scenarios', text: 'One line for each test case.' },
  { format: 'functional_csv', label: 'Functional tests (CSV)', file: 'csv', icon: 'scenarios', text: 'One line for each functional test, with duration and reason.' },
]

export const exportPath = (runId, format) => `/api/runs/${encodeURIComponent(runId)}/report/download?format=${format}`
