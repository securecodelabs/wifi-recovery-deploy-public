#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
yamllint deploy.yml verify.yml inventory.example.yml roles .yamllint.yml .ansible-lint
ansible-lint
ansible-playbook -i inventory.example.yml deploy.yml --syntax-check
ansible-playbook -i inventory.example.yml verify.yml --syntax-check
python -m unittest discover -s tests -p 'test_*.py' -v
