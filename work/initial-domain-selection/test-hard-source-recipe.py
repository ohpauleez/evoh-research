"""Meaningful lexical/integrity checks for the module-wide source transformation."""
import unittest
from hard_source_recipe import clean_text, licenses


class RecipeChecks(unittest.TestCase):
    def test_literals_are_not_comments(self):
        source = 'String s = "// literal /* unchanged */"; char c = \'/\'; // explanation\n'
        result = clean_text(source)
        self.assertIn('"// literal /* unchanged */"', result)
        self.assertIn("char c = '/';", result)
        self.assertNotIn('explanation', result)

    def test_text_blocks_are_preserved(self):
        literal = '"""\n// literal text\n/* literal text */\n"""'
        self.assertIn(literal, clean_text('String s = ' + literal + '; // prose\n'))

    def test_license_bytes_are_preserved(self):
        header = '/* Copyright 2026\r\n * Licensed under Example.  \r\n */'
        source = header + '\r\n/** answer-bearing prose */\r\nclass C {}\r\n'
        self.assertEqual(licenses(source), licenses(clean_text(source)))
        self.assertIn(header, clean_text(source))

    def test_documentation_only_import_stays_referenced(self):
        source = 'import example.Annotation;\n/** Explains the repair via {@link Annotation}. */\ninterface C {}\n'
        result = clean_text(source)
        self.assertIn('{@link Annotation}', result)
        self.assertNotIn('Explains the repair', result)

    def test_treatment_is_idempotent(self):
        source = 'import example.A;\n/** prose */\nclass C { void f() { try {} catch (Exception e) { /* prose */ } } }\n'
        self.assertEqual(clean_text(source), clean_text(clean_text(source)))


if __name__ == '__main__':
    unittest.main()
