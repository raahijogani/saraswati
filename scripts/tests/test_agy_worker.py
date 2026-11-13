"""Host-only orchestration tests; never runs backend Python or calls a model."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('agy_worker', Path(__file__).parents[1] / 'agy_worker.py')
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class ClassificationTests(unittest.TestCase):
    def check_result(self, *, response='Done', model='gemini-test', status='SUCCESS', denied=False, code=0):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'log'
            log.write_text('\n'.join(json.dumps(event) for event in [
                {'event': 'init', 'init': {'model': model}},
                {'event': 'result', 'result': {'status': status, 'response': response,
                 'denied_actions': [{'action': 'command'}] if denied else []}},
            ]))
            return worker.classify(log, 'gemini-test', code)

    def test_success_is_pending_review_not_approved(self):
        self.assertEqual(self.check_result(), (0, 'needs_review'))

    def test_false_zero_exit_with_no_response_is_failure(self):
        self.assertEqual(self.check_result(response=''), (3, 'failed'))

    def test_denial_or_unrequested_model_is_failure(self):
        self.assertEqual(self.check_result(denied=True), (3, 'failed'))
        self.assertEqual(self.check_result(model='other'), (3, 'failed'))

    def test_nonzero_and_unsuccessful_results_are_failure(self):
        self.assertEqual(self.check_result(code=124), (124, 'failed'))
        self.assertEqual(self.check_result(status='ERROR'), (3, 'failed'))


if __name__ == '__main__':
    unittest.main()
