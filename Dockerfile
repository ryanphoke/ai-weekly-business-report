# Lambda container image. pandas + matplotlib + numpy come close to the 250 MB limit
# for zip deployments, so a container image (10 GB limit) is the comfortable option.
FROM public.ecr.aws/lambda/python:3.13

COPY requirements.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements.txt

COPY report/ ${LAMBDA_TASK_ROOT}/report/
COPY scripts/ ${LAMBDA_TASK_ROOT}/scripts/
COPY data/ ${LAMBDA_TASK_ROOT}/data/
COPY lambda_function.py ${LAMBDA_TASK_ROOT}/

CMD ["lambda_function.handler"]
